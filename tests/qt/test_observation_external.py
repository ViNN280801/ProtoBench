"""Explicit device selection and offline fallback for external inputs."""

from collections.abc import Callable
from threading import Event
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from protobench.application.observation_external import External, Request
from protobench.application.exchange import Record
from protobench.application.observation import Source
from protobench.domain.devices import ChannelKind
from protobench.presentation.context import UiContext
from protobench.presentation.observation import ObservationWindow
from protobench.presentation.observation_inputs import InputDialog

pytestmark = pytest.mark.qt
METER = Source("dev", "Meter", manufacturer="Lab", address="1:2")
OTHER = Source("COM3", "COM3")


def _run(config: Request, emit: Callable[[Record], None], stopped: Event) -> None:
    emit(Record("", 1, 1, 1, ChannelKind.USB, "event", event="observation.ready"))
    emit(Record("", 2, 2, 2, ChannelKind.USB, "rx", b"abc"))
    stopped.wait(5)


def test_external_select_filter_and_tap_confirmation(qtbot: QtBot, ui_ctx: UiContext) -> None:
    app = External(lambda mode: (METER, OTHER), _run)
    dialog = InputDialog(ui_ctx, app, {"COM3"})
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.first.count() == 2)
    assert not dialog.start.isEnabled()
    dialog.search.setText("lab")
    assert dialog.first.count() == 1
    dialog.first.setCurrentIndex(0)
    assert dialog.start.isEnabled()
    dialog.mode.setCurrentIndex(dialog.mode.findData("tap"))
    qtbot.waitUntil(lambda: dialog.first.count() == 1)
    assert dialog.first.findData("COM3") == -1
    dialog.first.setCurrentIndex(0)
    assert not dialog.start.isEnabled()
    dialog.confirm.setChecked(True)
    assert dialog.start.isEnabled()
    assert dialog.request().second is None
    dialog.close()


@pytest.mark.parametrize("kind", list(ChannelKind))
def test_interface_picker_follows_channel_without_selecting_a_device(
    qtbot: QtBot, ui_ctx: UiContext, kind: ChannelKind
) -> None:
    modes: list[str] = []

    def choices(mode: str) -> tuple[Source, ...]:
        modes.append(mode)
        return (METER,)

    dialog = InputDialog(ui_ctx, External(choices, _run), set(), kind=kind)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.first.count() == 1)
    expected = {ChannelKind.SERIAL: "tap", ChannelKind.HID: "usb"}.get(kind, kind.value)
    assert modes == [expected]
    assert dialog.first.currentIndex() == -1 and not dialog.start.isEnabled()
    dialog.close()


def test_no_driver_offers_file_review(qtbot: QtBot, ui_ctx: UiContext) -> None:
    def missing(mode: str) -> tuple[Source, ...]:
        raise FileNotFoundError

    dialog = InputDialog(ui_ctx, External(missing, _run), set())
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.status.text() == ui_ctx.t("observation.usb_driver"))
    assert not dialog.start.isEnabled()
    dialog.close()


def test_external_dump_restart_and_disconnect(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path
) -> None:
    ui_ctx.external = External(lambda mode: (METER,), _run)
    window = ObservationWindow(ui_ctx, lambda: [], "")
    qtbot.addWidget(window)
    window.show()
    window.attach(Request("usb", METER))
    qtbot.waitUntil(lambda: window.model.rowCount() == 2)
    assert window.model.rows[-1].session == "dev" and window.live
    window.refresh()
    assert window.live
    window.record_to(tmp_path / "meter.pbtrace")
    window.start.click()
    qtbot.waitUntil(lambda: not window.live and not window.writing)
    window.close()
