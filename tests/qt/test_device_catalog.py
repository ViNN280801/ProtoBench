"""Catalog uses verified library entries and never opens a connection by itself."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from PySide6.QtCore import QBuffer, QIODevice, QTimer
from PySide6.QtGui import QColor, QImage, QImageWriter
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QListView,
    QMessageBox,
    QStyle,
    QStyleOptionComboBox,
    QWidget,
)

from protobench import lazy
from protobench.application.device_catalog import read_catalog
from protobench.application.photometer_example import photometer_protocol_draft
from protobench.application.sessions import Session
from protobench.application.settings.app_keys import CONFIRM_EXIT
from protobench.domain.devices import ChannelKind, DeviceInfo, DeviceKey, ScanResult
from protobench.domain.usb import HidSettings
from protobench.domain.model.experiment import (
    ExperimentDocument,
    LogStep,
    ProtocolRef,
    Role,
    StepKind,
)
from protobench.domain.network import TcpSettings
from protobench.domain.serial import SerialSettings
from protobench.domain.transport import ChannelState
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.protocol_editor import EditorFiles
from protobench.presentation import messages
from protobench.presentation.connection.device_catalog import DeviceCatalog
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from protobench.presentation.session_tab import SessionTab
from protobench.presentation.undo_qt import QtHistory

pytestmark = pytest.mark.qt


@pytest.fixture
def catalog(tmp_path: Path, ui_ctx: UiContext) -> EditorFiles:
    root = tmp_path / "library"
    root.mkdir()
    files = EditorFiles(lazy.load, ui_ctx.version, root)
    entries = []
    programs = []
    codec = ExperimentCodec(lazy.load)
    for key, name, slug in (
        ("demo_a", "Optical meter", "refractometer"),
        ("demo_b", "Meter B", "future_kind"),
    ):
        tree = photometer_protocol_draft(name, ui_ctx.version).tree()
        tree["protocol"].update(id=key, version="1")
        tree["channels"] = [
            {"id": "wire", "kind": "serial", "settings": {"baudrate": 19200}},
            {"id": "lan", "kind": "tcp_client", "settings": {"host": "127.0.0.1", "port": 18001}},
            {"id": "reports", "kind": "hid", "settings": {"report_id": 2, "report_length": 24}},
        ]
        doc = files.codec.validate(tree)
        (root / f"{key}.json").write_bytes(files.codec.encode(doc))
        entries.append(
            dict(
                kind="protocol",
                id=key,
                version="1",
                digest=doc.digest,
                path=f"{key}.json",
                device_class=slug,
            )
        )
        model = ExperimentDocument(
            id=f"check_{key}",
            name=f"Check {name}",
            app_version=ui_ctx.version,
            roles=(Role("meter", ProtocolRef(key, version="1", file=f"{key}.json")),),
            program=(LogStep(id="log", message="Ready"),),
        )
        raw = codec.encode(codec.from_model(model))
        (root / f"{model.id}.json").write_bytes(raw)
        programs.append(
            dict(
                kind="program",
                id=model.id,
                version="1",
                digest=hashlib.sha256(raw).hexdigest(),
                path=f"{model.id}.json",
            )
        )
    for manifest, records in (("manifest", entries), ("programs_manifest", programs)):
        (root / f"{manifest}.json").write_text(json.dumps({"entries": records}), encoding="utf-8")
    ui_ctx.protocol_files = lambda: files
    return files


@pytest.fixture
def session(qtbot: QtBot, ui_ctx: UiContext) -> Iterator[SessionTab]:
    tab = SessionTab(
        ui_ctx, Session("sample", "Bench"), QtHistory(lambda key, args: ui_ctx.t(key, **args))
    )
    qtbot.addWidget(tab)
    tab.show()
    try:
        yield tab
    finally:
        tab.shutdown()


def test_catalog_filters_class_name_identifier_and_language(
    qtbot: QtBot,
    ui_ctx: UiContext,
    catalog: EditorFiles,
    session: SessionTab,
) -> None:
    dialog = DeviceCatalog(ui_ctx, read_catalog(catalog), session)
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.devices.count() == 2
    assert dialog.program.count() == 2
    assert dialog.program.itemText(1) == "Check Optical meter"
    dialog.search.setText("dEmO_B")
    assert dialog.devices.count() == 1 and dialog.program.itemText(1) == "Check Meter B"
    dialog.category.setCurrentIndex(dialog.category.findData("refractometer"))
    assert dialog.devices.count() == 0
    assert not dialog.apply_button.isEnabled()
    dialog.search.setText("optical")
    assert dialog.devices.count() == 1
    assert dialog.apply_button.isEnabled()
    assert dialog.channel.count() == 3
    dialog.channel.setCurrentIndex(1)
    assert dialog.host.text() == "127.0.0.1"
    dialog.port.setValue(17013)
    ui_ctx.translator.set_language("ru")
    assert dialog.windowTitle() == ui_ctx.t("catalog.title")
    assert dialog.category.currentData() == "refractometer"
    assert dialog.channel.currentIndex() == 1
    dialog.host.clear()
    dialog.accept()
    assert dialog.problem.isVisible() and not dialog.result()
    dialog.host.setText("127.0.0.1")
    dialog.accept()
    assert dialog.selection is not None
    assert isinstance(dialog.selection.channel.settings, TcpSettings)
    assert dialog.selection.channel.settings.port == 17013


def test_catalog_sets_channel_protocol_and_only_the_selected_program(
    monkeypatch: pytest.MonkeyPatch, catalog: EditorFiles, session: SessionTab
) -> None:
    def pick(d: DeviceCatalog) -> int:
        assert d.baud.currentText() == "19200"
        d.serial_port.setText("COM5")
        d.baud.setCurrentText("38400")
        d.program.setCurrentIndex(1)
        d.accept()
        return QDialog.DialogCode.Accepted.value

    monkeypatch.setattr(DeviceCatalog, "exec", pick)
    session.catalog_button.click()
    assert session.protocol.reference_entry == catalog.entries()[0]
    draft = session.panel.draft()
    assert draft is not None and isinstance(draft.settings, SerialSettings)
    assert draft.settings.baudrate == 38400 and draft.settings.port == "COM5"
    assert session.programs.editor.model.id == "check_demo_a"
    assert session.work.currentWidget() is session.programs
    assert session.panel.channel is not None and session.panel.channel.state is ChannelState.CLOSED
    assert not session.programs.active


def test_cancel_does_not_replace_session(
    monkeypatch: pytest.MonkeyPatch, session: SessionTab, catalog: EditorFiles
) -> None:
    before = (session.protocol.draft, session.programs.editor, session.panel.draft())
    monkeypatch.setattr(DeviceCatalog, "exec", lambda _d: QDialog.DialogCode.Rejected.value)
    assert not session.open_catalog()
    assert (session.protocol.draft, session.programs.editor, session.panel.draft()) == before


def test_empty_catalog_is_normal_in_client(
    monkeypatch: pytest.MonkeyPatch, ui_ctx: UiContext, session: SessionTab, tmp_path: Path
) -> None:
    ui_ctx.protocol_files = lambda: EditorFiles(lazy.load, ui_ctx.version, tmp_path)
    monkeypatch.setattr(messages, "inform", lambda *a, **kw: None)
    assert not session.open_catalog()
    assert session.protocol.reference_entry is None


def test_class_menu_and_icons_match_cards(
    qtbot: QtBot, ui_ctx: UiContext, catalog: EditorFiles, session: SessionTab
) -> None:
    classes = (
        "refractometer",
        "spectrophotometer",
        "fluorimeter",
        "spectrofluorimeter",
        "capillary_electrophoresis",
        "autosampler",
        "pump",
        "column_thermostat",
        "degasser",
    )
    device, other = read_catalog(catalog)
    devices = tuple(
        replace(device, entry=replace(device.entry, device_class=key)) for key in classes
    )
    dialog = DeviceCatalog(ui_ctx, (*devices, other), session)
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.category.count() == len(classes) + 1
    for language in ("ru", "en"):
        ui_ctx.translator.set_language(language)
        dialog.category.showPopup()
        QApplication.processEvents()
        assert dialog.category.view().isVisible()
        dialog.category.hidePopup()
        for key in classes:
            index = dialog.category.findData(key)
            expected = ui_ctx.t(f"catalog.class.{key}")
            assert index > 0 and dialog.category.itemText(index) == expected
            icon = dialog.category.itemIcon(index)
            assert not icon.isNull()
            dialog.category.setCurrentIndex(index)
            assert dialog.devices.count() == 1
            row = dialog.devices.item(0)
            assert row.icon().cacheKey() == icon.cacheKey() and expected in row.text()
    dialog.category.setCurrentIndex(0)
    assert dialog.devices.count() == len(classes) + 1
    assert ui_ctx.t("catalog.other") in dialog.devices.item(len(classes)).text()
    dialog.reject()


def test_manual_device_selection_rechecks_last_scan(
    qtbot: QtBot, ui_ctx: UiContext, catalog: EditorFiles, session: SessionTab
) -> None:
    key = DeviceKey("serial", "usb:0011:0022:demo")
    device = DeviceInfo(ChannelKind.HID, (key,), "Meter", "test")
    scan = ScanResult(device.kind, (device,))
    dialog = DeviceCatalog(ui_ctx, read_catalog(catalog), session, last_scan=lambda _: scan)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.channel.setCurrentIndex(2)
    assert dialog.interface.count() == 2
    assert dialog.interface.currentIndex() == 0
    assert dialog.report_id.value() == 2
    dialog.report_length.setValue(32)
    dialog.interface.setCurrentIndex(1)
    scan = ScanResult(device.kind)
    dialog.accept()
    assert not dialog.result() and dialog.problem.isVisible()
    assert dialog.interface.count() == 1
    dialog.accept()
    assert dialog.selection is not None
    assert dialog.selection.channel.device is None
    assert dialog.selection.channel.settings == HidSettings(report_id=2, report_length=32)


def test_keep_current_program_and_reopen_edited_settings(
    monkeypatch: pytest.MonkeyPatch, catalog: EditorFiles, session: SessionTab
) -> None:
    before = session.programs.editor

    def choose(dialog: DeviceCatalog) -> int:
        dialog.search.setText("demo_b")
        dialog.baud.setCurrentText("0")
        dialog.accept()
        assert dialog.selection is None
        dialog.baud.setCurrentText("14400")
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(DeviceCatalog, "exec", choose)
    assert session.open_catalog()
    assert session.protocol.reference_entry == catalog.entries()[1]
    assert session.programs.editor is before
    assert session.work.currentWidget() is session.protocol

    def check(dialog: DeviceCatalog) -> int:
        assert dialog.devices.currentRow() == 1
        assert dialog.baud.currentText() == "14400"
        dialog.reject()
        return dialog.result()

    monkeypatch.setattr(DeviceCatalog, "exec", check)
    assert not session.open_catalog()


@pytest.mark.parametrize("edited", ["protocol", "program", "profile"])
def test_unsaved_changes_survive_canceling_replacement(
    monkeypatch: pytest.MonkeyPatch,
    session: SessionTab,
    catalog: EditorFiles,
    edited: str,
) -> None:
    def choose(dialog: DeviceCatalog) -> int:
        dialog.program.setCurrentIndex(1)
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(DeviceCatalog, "exec", choose)
    monkeypatch.setattr(messages, "ask", lambda *a, **kw: 1)
    if edited == "protocol":
        session.protocol.add_group.click()
        assert session.protocol.dirty
        monkeypatch.setattr(session.protocol.workspace, "unsaved", lambda *a, **kw: 1)
    elif edited == "program":
        assert session.programs.editor.add_step(StepKind.LOG)
        assert session.programs.editor.document.modified
    else:
        session.panel.set_kind(ChannelKind.TCP_CLIENT)
        session.panel.net_port.setValue(18429)
    before = (session.programs.editor, session.panel.draft(), session.protocol.draft)
    assert not session.open_catalog()
    assert (session.programs.editor, session.panel.draft(), session.protocol.draft) == before


def test_catalog_rejects_tampered_protocol(
    monkeypatch: pytest.MonkeyPatch, session: SessionTab, catalog: EditorFiles
) -> None:
    (catalog.library / "demo_a.json").write_bytes((catalog.library / "demo_b.json").read_bytes())
    monkeypatch.setattr(messages, "inform", lambda *a, **kw: None)
    assert not session.open_catalog()
    assert session.protocol.reference_entry is None


def test_legacy_entries_and_missing_channel(
    qtbot: QtBot, ui_ctx: UiContext, session: SessionTab, catalog: EditorFiles
) -> None:
    manifest = catalog.library / "manifest.json"
    data = json.loads(manifest.read_text())
    del data["entries"][0]["device_class"]
    data["entries"][1]["device_class"] = ["bad"]
    manifest.write_text(json.dumps(data))
    device, other = read_catalog(catalog)
    assert not device.entry.device_class and not other.entry.device_class
    dialog = DeviceCatalog(ui_ctx, (replace(device, channels=(), programs=()),), session)
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.problem.isVisible() and not dialog.apply_button.isEnabled()
    dialog.accept()
    assert dialog.selection is None
    dialog.reject()


def test_catalog_binding_waits_for_open_session(
    qtbot: QtBot,
    ui_ctx: UiContext,
    monkeypatch: pytest.MonkeyPatch,
    catalog: EditorFiles,
) -> None:
    def choose(dialog: DeviceCatalog) -> int:
        dialog.channel.setCurrentIndex(1)
        dialog.program.setCurrentIndex(1)
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(DeviceCatalog, "exec", choose)
    monkeypatch.setattr(messages, "inform", lambda *a, **kw: None)
    ui_ctx.settings.set(CONFIRM_EXIT, False)
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    window.show()
    try:
        tab = window.tab_for(window.sessions.sessions[0])
        channel = tab.panel.channel
        assert channel is not None
        assert tab.open_catalog()
        assert channel.state is ChannelState.CLOSED
        assert tab.programs.editor.path is None
        assert not tab.programs.bindings().get("meter")
        with monkeypatch.context() as active:
            active.setattr(type(channel), "state", property(lambda _: ChannelState.OPEN))
            window._sync_program_sessions()
            assert tab.programs.bindings()["meter"] == channel.session_id
            assert tab.programs.preflight_issues() == ()
            assert not tab.open_catalog()
            assert not tab.programs.active
    finally:
        window.shutdown()


@pytest.mark.parametrize("channel", ["serial", "invalid", "tcp"])
def test_unsaved_channel_edits_survive_selecting_another_device(
    session: SessionTab, catalog: EditorFiles, ui_ctx: UiContext, channel: str
) -> None:
    """Exercise both modal dialogs and edit the actual session connection controls."""
    row = 0
    notices: list[str] = []

    def respond() -> None:
        modal = QApplication.activeModalWidget()
        if isinstance(modal, DeviceCatalog):
            modal.devices.setCurrentRow(row)
            modal.channel.setCurrentIndex(1 if channel == "tcp" else 0)
            modal.apply_button.click()
        elif isinstance(modal, QMessageBox):
            notices.append(modal.text())
            modal.reject()

    timer = QTimer()
    timer.timeout.connect(respond)
    timer.start(10)
    panel = session.panel
    try:
        assert session.open_catalog()
        assert panel.saved is None
        assert not panel.modified()
        assert session.protocol.reference_entry == catalog.entries()[0]
        row = 1
        if channel == "tcp":
            panel.net_port.setValue(18003)
        else:
            panel.baud.setCurrentText("38400" if channel == "serial" else "0")
        edited = panel.draft()
        assert (edited is None) == (channel == "invalid")
        assert not session.open_catalog()
        assert notices == [ui_ctx.t("connection_profiles.discard")]
        assert panel.modified() and panel.draft() == edited
        assert session.protocol.reference_entry == catalog.entries()[0]
        if channel == "tcp":
            assert panel.net_port.value() == 18003
            panel.net_port.setValue(18001)
        else:
            assert panel.baud.currentText() == ("38400" if channel == "serial" else "0")
            panel.baud.setCurrentText("19200")
        assert not panel.modified()
        assert session.open_catalog()
        assert session.protocol.reference_entry == catalog.entries()[1]
        assert notices == [ui_ctx.t("connection_profiles.discard")]
    finally:
        timer.stop()


@pytest.mark.parametrize("edited", [False, True])
def test_same_type_channels_restore_exact_match_or_explicit_session_settings(
    qtbot: QtBot, session: SessionTab, ui_ctx: UiContext, catalog: EditorFiles, edited: bool
) -> None:
    device = read_catalog(catalog)[0]
    first = device.channels[1][1]
    assert isinstance(first.settings, TcpSettings)
    second = replace(first, settings=replace(first.settings, port=18842))
    device = replace(device, channels=(("first", first), ("second", second)))
    session.panel.apply_draft(second, None)
    if edited:
        session.panel.net_port.setValue(18417)
    draft = session.panel.draft()
    assert draft is not None
    dialog = DeviceCatalog(ui_ctx, (device,), session, device.entry, draft)
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.channel.count() == (3 if edited else 2)
    assert dialog.channel.currentIndex() == (2 if edited else 1)
    ui_ctx.translator.set_language("ru")
    expected = ui_ctx.t("catalog.session_channel") if edited else "second"
    assert dialog.channel.currentText().endswith(expected)
    assert dialog.port.value() == (18417 if edited else 18842)
    dialog.channel.setCurrentIndex(0)
    assert dialog.port.value() == 18001
    dialog.channel.setCurrentIndex(1)
    assert dialog.port.value() == 18842
    if edited:
        dialog.channel.setCurrentIndex(2)
        assert dialog.port.value() == 18417
    dialog.accept()
    assert dialog.selection is not None and dialog.selection.channel == draft


def _test_png(color: str, fmt: bytes = b"png") -> bytes:
    image = QImage(200, 100, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    buffer = QBuffer()
    assert buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert QImageWriter(buffer, fmt).write(image)
    return bytes(buffer.data().data())


@pytest.mark.parametrize("language", ["en", "ru"])
def test_catalog_cards_keep_class_icons_and_fit_selected_preview(
    qtbot: QtBot, ui_ctx: UiContext, catalog: EditorFiles, language: str
) -> None:
    ui_ctx.themes.apply("lagoon")
    ui_ctx.translator.set_language(language)
    device, other = read_catalog(catalog)
    color = "#d305b2"
    entry = replace(device.entry, preview_png=_test_png(color))
    parent = QWidget()
    qtbot.addWidget(parent)
    dialog = DeviceCatalog(ui_ctx, (replace(device, entry=entry), other), parent)
    dialog.resize(1100, 650)
    dialog.show()
    QApplication.processEvents()
    assert dialog.preview.isVisible()
    assert dialog.devices.viewMode() == QListView.ViewMode.IconMode
    first = dialog.devices.item(0)
    assert first.icon().cacheKey() == dialog.category.itemIcon(1).cacheKey()
    card = dialog.devices.visualItemRect(first)
    assert card.top() == dialog.devices.visualItemRect(dialog.devices.item(1)).top()
    thumb = dialog.devices.viewport().grab(card).toImage()
    assert thumb.pixelColor(thumb.width() // 2, thumb.height() // 3) == QColor(color)
    for width in (1100, 820, 720):
        dialog.resize(width, 482)
        QApplication.processEvents()
        preview = dialog.preview.grab().toImage()
        x = preview.width() // 2
        y = preview.height() // 2
        displayed = sum(preview.pixelColor(i, y) == QColor(color) for i in range(preview.width()))
        height = sum(preview.pixelColor(x, i) == QColor(color) for i in range(preview.height()))
        assert displayed > thumb.width() // 2
        assert abs(displayed - 2 * height) <= 3
    for picker in (dialog.channel, dialog.program):
        option = QStyleOptionComboBox()
        picker.initStyleOption(option)
        edit = picker.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox,
            option,
            QStyle.SubControl.SC_ComboBoxEditField,
            picker,
        )
        assert edit.width() >= picker.fontMetrics().horizontalAdvance(picker.currentText())
        assert picker.currentText() in picker.toolTip()
    dialog.devices.setCurrentRow(1)
    assert not dialog.preview.isVisible()
    assert dialog.name.text() == other.name
    dialog.search.setText(device.entry.key)
    assert dialog.preview.isVisible()
    dialog.search.setText("no match")
    assert not dialog.preview.isVisible() and not dialog.apply_button.isEnabled()
    dialog.reject()


def test_catalog_bad_or_missing_png_keeps_selection_and_form(
    qtbot: QtBot, ui_ctx: UiContext, catalog: EditorFiles
) -> None:
    device, other = read_catalog(catalog)
    parent = QWidget()
    qtbot.addWidget(parent)
    for raw in (b"", b"bad", _test_png("#007777", b"bmp")):
        entry = replace(device.entry, preview_png=raw)
        dialog = DeviceCatalog(ui_ctx, (replace(device, entry=entry), other), parent)
        dialog.show()
        assert not dialog.preview.isVisible()
        assert not dialog.devices.item(0).icon().isNull()
        assert dialog.program.count() == 2 and dialog.channel.count() == 3
        dialog.accept()
        assert dialog.selection is not None and dialog.selection.entry == entry


def test_reset_channel_restores_only_selected_preset(
    qtbot: QtBot, ui_ctx: UiContext, catalog: EditorFiles, session: SessionTab
) -> None:
    dialog = DeviceCatalog(ui_ctx, read_catalog(catalog), session)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.channel.setCurrentIndex(1)
    dialog.program.setCurrentIndex(1)
    dialog.host.setText("localhost")
    dialog.port.setValue(17171)
    dialog.reset_button.click()
    assert (dialog.host.text(), dialog.port.value()) == ("127.0.0.1", 18001)
    assert dialog.program.currentIndex() == 1 and dialog.selection is None
    assert dialog.channel.currentIndex() == 1
    dialog.search.setText("missing")
    assert not dialog.reset_button.isEnabled()
    dialog.reject()
