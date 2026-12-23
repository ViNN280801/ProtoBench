"""Protocol hints use the window's scan cache without touching a session or a device."""

from collections.abc import Iterator
from dataclasses import replace
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QInputDialog, QListView, QPushButton
from pytestqt.qtbot import QtBot

from protobench.application.connection_profiles import ChannelDraft, Retry
from protobench.application.protocol_editor import Row
from protobench.application.sessions import Session
from protobench.domain.devices import ChannelKind, DeviceInfo, DeviceKey, ScanResult
from protobench.domain.usb import HidSettings, UsbSettings
from protobench.infrastructure.transports.usb import HidBackend, UsbBackend
from protobench.infrastructure.transports.worker import ChannelWorker
from protobench.presentation import messages
from protobench.presentation.context import UiContext
from protobench.presentation.session_tab import SessionTab
from protobench.presentation.undo_qt import QtHistory

pytestmark = pytest.mark.qt

KEY = DeviceKey("serial", "usb:aaaa:bbbb:ABC")
OTHER = DeviceKey("location", "usb:aaaa:bbbb@2-3")


@pytest.fixture
def tab(ui_ctx: UiContext, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> Iterator[SessionTab]:
    ui_ctx.discovery = None
    history = QtHistory(lambda key, args: ui_ctx.t(key, **args))
    widget = SessionTab(ui_ctx, Session("s", "Test"), history)
    qtbot.addWidget(widget)
    guard = Mock(side_effect=AssertionError("unexpected device operation"))
    monkeypatch.setattr(widget.bridge, "refresh", guard)
    monkeypatch.setattr(widget.bridge, "want", guard)
    monkeypatch.setattr(ChannelWorker, "submit", guard)
    monkeypatch.setattr(UsbBackend, "open", guard)
    monkeypatch.setattr(HidBackend, "open", guard)
    yield widget
    guard.assert_not_called()
    widget.shutdown()


def _start(tab: SessionTab, kind: ChannelKind, settings: dict[str, object]) -> QPushButton:
    tab.protocol.change(
        Row(), "channels", [{"id": "hint", "kind": kind.value, "settings": settings}]
    )
    button = tab.protocol.details.fields["profile"]
    assert isinstance(button, QPushButton)
    return button


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        (
            {"transfer": "control", "request_type": 192, "request": 7, "length": 0},
            UsbSettings(transfer="control", request_type=192, request=7, length=0),
        ),
        (
            {"report": "feature", "report_id": 4, "report_length": 32},
            HidSettings(report="feature", report_id=4, report_length=32),
        ),
    ],
)
def test_choose_device_for_profile(
    tab: SessionTab,
    monkeypatch: pytest.MonkeyPatch,
    settings: dict[str, object],
    expected: UsbSettings | HidSettings,
) -> None:
    area = tab.protocol
    ctx = area.ctx
    kind = ChannelDraft(expected).kind
    first = DeviceInfo(kind, (KEY,), "Same name", "fixture1")
    second = DeviceInfo(kind, (OTHER,), "Same name", "fixture2")
    tab.bridge._deliver(ScanResult(kind, (first, second)))
    book = ctx.channel_kinds
    assert book
    previous = ChannelDraft(type(expected)(), Retry(True), KEY)
    book.set("s", kind)
    book.set_device("s", previous, first)
    button = _start(tab, kind, settings)
    before = area.draft.tree()
    prompts: list[str] = []

    def accept(dialog: QInputDialog) -> int:
        prompts.append(dialog.labelText())
        if len(prompts) == 2:
            assert ctx.t(f"connection.kind.{kind.value}") in dialog.labelText()
            assert dialog.textValue() == ""
            assert dialog.testOption(QInputDialog.InputDialogOption.UseListViewForComboBoxItems)
            dialog.show()
            view = next(v for v in dialog.findChildren(QListView) if v.isVisible())
            assert len(dialog.comboBoxItems()) == 2
            assert KEY.value in dialog.comboBoxItems()[0]
            assert OTHER.value in dialog.comboBoxItems()[1]
            view.setCurrentIndex(view.model().index(1, 0))
            ctx.translator.set_language("ru")
            assert dialog.windowTitle() == ctx.t("editor.profile")
            assert dialog.cancelButtonText() == ctx.t("common.cancel")
            assert OTHER.value in dialog.textValue()
            dialog.hide()
        elif len(prompts) == 3:
            dialog.setTextValue("Fixture")
            tab.bridge._deliver(ScanResult(kind, (second, first)))
        return 1

    monkeypatch.setattr(QInputDialog, "exec", accept)
    notices = Mock()
    monkeypatch.setattr(messages, "inform", notices)
    created = Mock()
    area.profile_created.connect(created)
    button.click()

    notices.assert_not_called()
    created.assert_called_once_with()
    entries, errors = ctx.connection_files.list_profiles()
    assert not errors and len(entries) == 1
    profile = entries[0].profile
    assert profile.name == "Fixture"
    assert profile.channel == ChannelDraft(expected, device=OTHER)
    assert profile.protocol is None and profile.alias is None
    assert area.draft.tree() == before
    assert book.device("s") == (previous, first)
    tab.history.stack.undo()
    assert ctx.connection_files.list_profiles() == ([], 0)
    tab.history.stack.redo()
    assert ctx.connection_files.list_profiles()[0][0].profile == profile


@pytest.mark.parametrize("kind", [ChannelKind.USB, ChannelKind.HID])
@pytest.mark.parametrize(
    "case", ["missing", "ambiguous", "path", "cancel", "name", "lost", "changed"]
)
def test_no_device_profile_on_cancel_or_unstable_selection(
    tab: SessionTab, monkeypatch: pytest.MonkeyPatch, kind: ChannelKind, case: str
) -> None:
    row = DeviceInfo(kind, (KEY,), "Fixture", "target")
    scan = ScanResult(kind, (row,))
    if case == "ambiguous":
        scan = ScanResult(kind, (row, replace(row, open_target="other")))
    elif case == "path":
        scan = ScanResult(kind, (replace(row, keys=(DeviceKey("path", "target"),)),))
    if case != "missing":
        tab.bridge._deliver(scan)
    button = _start(tab, kind, {})
    before = tab.history.stack.index()
    prompts: list[str] = []

    def respond(dialog: QInputDialog) -> int:
        prompts.append(dialog.labelText())
        if len(prompts) == 2:
            if case == "cancel":
                return 0
            dialog.setTextValue(dialog.comboBoxItems()[0])
        elif len(prompts) == 3:
            if case == "name":
                return 0
            dialog.setTextValue("Fixture")
            if case == "lost":
                tab.bridge._deliver(ScanResult(kind))
            if case == "changed":
                tab.bridge._deliver(ScanResult(kind, (replace(row, system_name="Other"),)))
        return 1

    monkeypatch.setattr(QInputDialog, "exec", respond)
    notices = Mock()
    monkeypatch.setattr(messages, "inform", notices)
    button.click()

    assert tab.protocol.ctx.connection_files.list_profiles() == ([], 0)
    assert tab.history.stack.index() == before
    if case in ("cancel", "name"):
        notices.assert_not_called()
        assert len(prompts) == (2 if case == "cancel" else 3)
    else:
        notices.assert_called_once()
        assert tab.protocol.ctx.t(f"connection.kind.{kind.value}") in notices.call_args.args[2]
        assert len(prompts) == (3 if case in ("lost", "changed") else 1)
