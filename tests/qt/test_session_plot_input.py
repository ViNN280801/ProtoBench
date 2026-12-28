"""Decoded replies feed only the session that received the frame."""

import pytest
from pytestqt.qtbot import QtBot

from protobench.application.settings.app_keys import CONFIRM_EXIT
from protobench.domain.receive.fields import BlockValue
from protobench.domain.receive.stream import Received
from protobench.domain.transport import Frame
from protobench.domain.validation import issue
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from protobench.presentation.session_tab import SessionTab

pytestmark = pytest.mark.qt


def test_reply_plot_navigation_and_isolation(qtbot: QtBot, ui_ctx: UiContext) -> None:
    ui_ctx.settings.set(CONFIRM_EXIT, False)
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    window.use_desktop()
    window.show()
    tab = window.tabs.currentWidget()
    assert isinstance(tab, SessionTab)
    assert window.desktop is not None
    window.desktop.navigate("plots")
    tab.plots.action.click()
    assert window.desktop.section == "terminal"
    fields = (BlockValue("temperature", "temperature", "field", 0, 1, 19, b"\x13", field=True),)
    for error in (issue("receive.error.token"), None):
        reply = Received(b"\x13", b"\x13", 1, problem=error, values=fields, command_id="read")
        assert tab.panel.channel is not None
        tab.panel.channel._notify(Frame(1, reply.wire, received=reply))
        assert tab.plots.field_combo.count() == int(error is None)
    window.desktop.navigate("plots")
    tab.plots.action.click()
    (canvas,) = tab.plots.canvases
    assert canvas.series.points(canvas.settings.curves[0].id) == ((0.0, 19.0),)
    window.new_session()
    other = window.tabs.currentWidget()
    assert isinstance(other, SessionTab)
    assert other.plots.field_combo.count() == 0
    assert tab.plots.field_combo.count() == 1
