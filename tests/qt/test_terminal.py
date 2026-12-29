from __future__ import annotations
from time import perf_counter
from pathlib import Path
import pytest
from pytestqt.qtbot import QtBot
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from protobench.app import build
from protobench.application.settings import app_keys as keys
from protobench.domain.devices import ChannelKind
from protobench.domain.simulator import Echo
from protobench.infrastructure.simulator_net import tcp_server
from protobench.presentation.main_window import MainWindow
from protobench.presentation.context import UiContext
from protobench.domain.transport import Rx, Tx
from protobench.presentation.desktop import Desktop
from qt.test_desktop import desktop as desktop


def test_s1_echo(qtbot: QtBot, tmp_path: Path) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    with tcp_server(Echo()) as server:
        start = perf_counter()
        ctx = build(app, tmp_path / "s1.ini")
        ctx.settings.set(keys.CONFIRM_EXIT, False)
        window = MainWindow(ctx)
        qtbot.addWidget(window)
        window.show()
        tab = window.tab_for(window.sessions.sessions[0])
        panel = tab.panel
        combo = panel.type_combo
        for _ in range(combo.findData(ChannelKind.TCP_CLIENT.value)):
            QTest.keyClick(combo, Qt.Key.Key_Down)
        panel.net_host.setText("127.0.0.1")
        panel.net_port.setValue(server.port)
        panel.connect_button.click()
        terminal = tab.terminal
        terminal.line.setText("00 ff 41")
        qtbot.waitUntil(terminal.send.isEnabled, timeout=3000)
        panel.network_advanced.tls_enabled.setChecked(True)
        terminal.send.click()
        assert server.poll(2)
        qtbot.waitUntil(lambda: tab.log.stats.rx_bytes == 3, timeout=3000)
        model = window.exchange.table
        qtbot.waitUntil(lambda: any(r.direction == "rx" for r in model.rows))
        elapsed = perf_counter() - start
        print(f"S1 {elapsed:.3f} s")
        assert elapsed < 30
        packets = [r for r in model.rows if r.direction in ("rx", "tx")]
        assert len(packets) == 2 and all(
            r.channel == ChannelKind.TCP_CLIENT and not r.tls for r in packets
        )
        assert not tab.log.tls
        panel.network_advanced.tls_enabled.setChecked(False)
        assert model.rows[-1].raw == b"\x00\xffA"
        assert model.data(model.index(len(model.rows) - 1, 4)) == "00 FF 41"
        assert "." in str(model.data(model.index(len(model.rows) - 1, 0)))
        terminal.line.clear()

        QTest.keyClick(terminal.line, Qt.Key.Key_Up)
        assert terminal.line.text() == "00 ff 41"
        assert panel.channel
        lease = panel.channel.acquire("experiment")
        terminal.send.click()
        assert not terminal.send.isEnabled()
        lease.release()
        terminal.count.setValue(2)
        terminal.period.setValue(50)
        qtbot.waitUntil(terminal.repeat_toggle.isEnabled)
        terminal.repeat_toggle.click()
        qtbot.waitUntil(lambda: tab.log.stats.tx_frames == 3)
        assert not terminal.repeat_toggle.isChecked()
        terminal.reset.click()
        assert tab.log.stats.tx_bytes == 0
        window.close()


@pytest.fixture
def work(qtbot: QtBot, ui_ctx: UiContext) -> MainWindow:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    window.show()
    return window


def test_dock_sessions(work: MainWindow) -> None:
    dock = work.exchange
    first = work.tab_for(work.sessions.sessions[0])
    first.log.post(Rx(2, b"foo"))
    session = work.new_session()
    assert session
    second = work.tab_for(session)
    second.log.post(Tx(1, b"bar", 1))
    dock.refresh()
    assert len(dock.table.rows) == 1
    dock.scope.setCurrentIndex(1)
    assert [r.raw for r in dock.table.rows] == [b"bar", b"foo"]
    dock.search.setText("66 6f")
    assert [r.raw for r in dock.table.rows] == [b"foo"]
    dock.search.clear()
    dock.collapse.click()
    assert dock.isHidden() and dock.strip.isVisible()
    work.actions_["view_exchange"].trigger()
    assert dock.isVisible() and dock.strip.isHidden()
    dock.clear_log()
    assert not dock.table.rows


def test_capture_lifecycle(
    work: MainWindow, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, qtbot: QtBot
) -> None:
    from protobench.application.settings import monitor
    from protobench.presentation import messages
    from PySide6.QtWidgets import QFileDialog

    warnings: list[str] = []

    def allow(_parent: object, _title: str, text: str, *_args: object, **_kwargs: object) -> int:
        warnings.append(text)
        return 0

    monkeypatch.setattr(messages, "ask", allow)
    monkeypatch.setattr(messages, "inform", allow)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    dock = work.exchange
    controls = dock.capture
    controls.choose()
    assert work.ctx.settings.get(monitor.FOLDER) == str(tmp_path)
    first = work.tab_for(work.sessions.sessions[0])
    first.panel.set_kind(ChannelKind.SERIAL)
    controls.format.setCurrentIndex(controls.format.findData("pcapng"))
    controls.toggle.click()
    assert work.ctx.t("monitor.unsupported") in warnings
    assert not controls.writers
    first.panel.set_kind(ChannelKind.TCP_CLIENT)
    first.panel.network_advanced.tls_enabled.setChecked(True)
    assert first.log.tls
    work.actions_["capture_start"].trigger()
    assert warnings[-1] == work.ctx.t("monitor.plaintext")
    writer = controls.writers[first.session.id, "pcapng", False]
    qtbot.waitUntil(lambda: writer.progress.state == "active")
    first.log.post(Tx(1, b"test", 1))
    dock.refresh()
    dock.save.click()
    other = controls.writers[first.session.id, "pcapng", True]
    assert other.wait(2) and other.progress.state == "done"
    dock.clear_log()
    first.log.post(Rx(2, b"reply"))
    dock.collapse.click()
    assert work.new_session()
    work._rates()
    assert work.capture_status.isVisible()
    assert first.session.name in work.capture_status.text()
    work.actions_["capture_stop"].trigger()
    assert not writer.wait(0.001)
    work.go_to_session(1)
    work.actions_["capture_stop"].trigger()
    assert writer.wait(2) and writer.progress.confirmed == 2
    assert len(list(tmp_path.glob("*plaintext.pcapng"))) == 2
    assert not work.ctx.translator.missing


def test_view_controls(work: MainWindow) -> None:
    from protobench.application.settings import monitor
    from protobench.domain.transport import ChannelError

    dock = work.exchange
    dock.restore_panel()
    log = work.tab_for(work.sessions.sessions[0]).log
    dock.byte_mode.setCurrentIndex(1)
    dock.clock.setCurrentIndex(1)
    assert work.ctx.settings.get(monitor.VIEW) == "ascii"
    assert work.ctx.settings.get(monitor.CLOCK) == "relative"
    dock.pause.click()
    log.post(Rx(1, b"hello", "peer1"))
    log.post(Tx(2, b"x", 1, peer="peer2"))
    log.post(ChannelError("channel.error.not_open"))
    dock.refresh()
    assert "+3" in dock.tail.text()
    dock.tail.click()
    assert not dock.pause.isChecked()
    dock._filter("rx", "peer1")
    assert len(dock.table.rows) == 1
    dock.view.selectRow(0)
    dock.copy.click()
    assert "hello" in QApplication.clipboard().text()
    dock.detail_copy.click()
    assert "peer1" in QApplication.clipboard().text()
    dock._column(4, False)
    assert dock.view.isColumnHidden(4)
    dock.decode.click()
    assert not dock.view.isColumnHidden(4) and dock.view.isColumnHidden(5)
    dock.decode.click()
    assert dock.view.isColumnHidden(4)
    dock._filter("errors", "")
    assert len(dock.table.rows) == 1 and dock.table.rows[0].error
    dock._filter("", "")
    work.ctx.settings.set(monitor.LIMIT, 1)
    assert dock.table.lost == 2 and dock.lost.isVisible()
    dock.scope.setCurrentIndex(2)
    dock._select(log.session, True)
    assert dock.table.rowCount() == 1
    dock._select(log.session, False)
    assert dock.table.rowCount() == 0
    dock.scope.setCurrentIndex(0)
    dock.float.click()
    assert dock.isFloating()
    dock.float.click()
    assert not dock.isFloating()


def test_quick_buttons_and_server_target(work: MainWindow) -> None:
    from protobench.application.settings import monitor
    from protobench.domain.terminal import CommandLine
    from protobench.presentation.areas.quick import Shortcut
    from protobench.domain.transport import PeersChanged, TransactionDone, TxStatus
    from unit.test_channel_session import make_session

    tab = work.tab_for(work.sessions.sessions[0])
    t = tab.terminal
    t.mode.setCurrentIndex(1)
    t.ending.setCurrentIndex(3)
    t.line.setText(r"\xGG")
    assert t.line.property("invalid")
    t.line.setText(r"A\x80")
    t.period.setValue(30)
    t.count.setValue(4)
    assert work.ctx.settings.get(monitor.PERIOD) == 30
    assert work.ctx.settings.get(monitor.TIMES_SENT) == 4
    assert work.ctx.settings.get(monitor.ENDING) == "crlf"
    t.buttons.store(None, Shortcut("A", t.current()))
    assert len(t.buttons.buttons) == 1
    session, worker, _ = make_session()
    t.bind(session, tab.log)
    t.set_server_mode(True)
    session.open()
    session.drain_control()
    assert not t.send.isEnabled()
    worker.emit(PeersChanged(("p1", "p2")))
    session.drain_control()
    t.target.setCurrentIndex(1)
    t.peer.setCurrentIndex(1)
    t.buttons.buttons[0].click()
    (request,) = worker.requests
    assert request.data == b"A\x80\r\n" and request.target == "p2"
    worker.emit(TransactionDone(request.tx_id, TxStatus.SENT))
    session.drain_control()
    t.buttons.store(0, Shortcut("B", CommandLine("text", "Hi")))
    assert t.buttons.buttons[0].text() == "B"
    t.buttons.store(0, None)
    assert not t.buttons.buttons
    t.count.setValue(0)
    t.repeat_toggle.click()
    assert t.repeat_toggle.isChecked()
    worker.emit(TransactionDone(worker.requests[-1].tx_id, TxStatus.SENT))
    worker.emit(PeersChanged(("p1",)))
    session.drain_control()
    t._tick()
    assert not t.repeat_toggle.isChecked()
    assert len(worker.requests) == 2


def test_closed_narrow_tab_releases_its_panel(work: MainWindow) -> None:
    from PySide6.QtCore import QCoreApplication, QEvent
    from shiboken6 import isValid

    work.resize(960, 600)
    QApplication.processEvents()
    panel = work.tab_for(work.sessions.sessions[0]).panel
    work.close_current_session()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not isValid(panel)


def test_preferences_reopened(work: MainWindow, qtbot: QtBot) -> None:
    from protobench.application.settings import monitor
    from protobench.presentation.areas.quick import Shortcut
    from protobench.domain.terminal import CommandLine
    from protobench.presentation.settings_window import SettingsWindow

    page = SettingsWindow(work.ctx, work, "behaviour")
    page.record_limit.setValue(123)
    assert work.ctx.settings.get(monitor.LIMIT) == 123
    page.reject()
    d = work.exchange
    d.decode.setChecked(False)
    d.byte_mode.setCurrentIndex(3)
    d.pause.setChecked(True)
    d.view.setColumnWidth(0, 184)
    d.view.horizontalHeader().moveSection(0, 1)
    d.collapse.click()
    t = work.tab_for(work.sessions.sessions[0]).terminal
    t.buttons.store(None, Shortcut("HELLO", CommandLine("hex", "ab")))
    work.close()
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = build(app, work.ctx.settings_path)
    other = MainWindow(ctx)
    qtbot.addWidget(other)
    other.show()
    d = other.exchange
    assert d.strip.isVisible() and d.isHidden()
    assert d.pause.isChecked() and not d.decode.isChecked()
    assert d.byte_mode.currentData() == "decimal"
    assert d.view.columnWidth(0) == 184 and d.view.horizontalHeader().visualIndex(0) == 1
    assert ctx.settings.get(monitor.LIMIT) == 123
    assert len(other.tab_for(other.sessions.sessions[0]).terminal.buttons.buttons) == 1
    assert not d.capture.writers
    other.close()


def test_interactive_menus(work: MainWindow, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtWidgets import QInputDialog, QMenu
    from PySide6.QtCore import QPoint
    from protobench.application.settings import monitor
    from protobench.presentation import messages
    from protobench.domain.terminal import CommandLine

    names = iter(["first", "second", "Layout A", "Layout B"])

    def accept(dialog: QInputDialog) -> int:
        if dialog.inputMode() == QInputDialog.InputMode.IntInput:
            dialog.setIntValue(5)
        else:
            dialog.setTextValue(next(names))
        return 1

    monkeypatch.setattr(QInputDialog, "exec", accept)
    monkeypatch.setattr(messages, "ask", lambda *_a, **_kw: 0)
    dock = work.exchange
    tab = work.tab_for(work.sessions.sessions[0])
    t = tab.terminal
    t.line.setText("41")
    t.quick_add.click()
    assert t.buttons.items[0].name == "first"
    for i in range(3):
        t.line.setText("42")
        t.buttons._menu(0, QPoint())
        popup = QApplication.activePopupWidget()
        assert isinstance(popup, QMenu)
        popup.actions()[i].trigger()
        popup.close()
        if i == 0:
            assert t.buttons.items[0].name == "second"
        elif i == 1:
            assert t.buttons.items[0].line == CommandLine("hex", "42")
    assert not t.buttons.items
    tab.log.post(Rx(1, b"abc", "peer"))
    dock.refresh()
    dock.filter.click()
    popup = QApplication.activePopupWidget()
    assert isinstance(popup, QMenu)
    actions = popup.actions()
    for menu_action, index in zip(actions[:4], (2, 1, 1, 3), strict=True):
        menu = menu_action.menu()
        assert isinstance(menu, QMenu)
        menu.actions()[index].trigger()
    next(action for action in actions if action.text() == work.ctx.t("monitor.follow")).trigger()
    popup.close()
    assert dock.pause.isChecked() and dock.table.precision == 3
    assert dock.table.filter.client == "peer" and dock.table.filter.direction == "rx"
    assert dock.view.isColumnHidden(1)
    dock.scope.setCurrentIndex(2)
    dock.scope.activated.emit(2)
    popup = QApplication.activePopupWidget()
    assert isinstance(popup, QMenu)
    popup.actions()[0].trigger()
    popup.close()
    assert dock.selected() == [tab.log]
    dock.capture.menu.actions()[2].trigger()
    dock.capture.menu.actions()[3].trigger()
    assert work.ctx.settings.get(monitor.SIZE) == 5
    assert work.ctx.settings.get(monitor.COUNT) == 5
    layouts = work.layouts
    layouts.menu.actions()[-1].trigger()
    for i in range(4):
        layouts.retranslate()
        entries = layouts.menu.actions()
        sub = entries[-1].menu()
        assert isinstance(sub, QMenu)
        sub.actions()[i].trigger()
        if i == 2:
            assert "Layout B" in layouts.saved
    assert not layouts.saved


def test_eviction_filter_and_scroll(work: MainWindow) -> None:
    from protobench.application.settings import monitor

    work.ctx.settings.set(monitor.LIMIT, 30)
    first = work.tab_for(work.sessions.sessions[0])
    dock = work.exchange
    for n in range(30):
        first.log.post(Rx(n, b"a"))
    dock.refresh()
    QApplication.processEvents()
    bar = dock.view.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(0)
    assert dock.pause.isChecked()
    first.log.post(Rx(31, b"b"))
    dock.refresh()
    assert dock.table.rows[0].seq == 2 and dock.table.lost == 1
    dock.tail.click()
    assert bar.value() == bar.maximum()
    second = work.new_session()
    assert second
    dock.scope.setCurrentIndex(1)
    work.tab_for(second).log.post(Rx(3, b"abc"))
    dock.refresh()
    assert [r.raw for r in dock.table.rows[:4]] == [b"a", b"a", b"a", b"abc"]
    dock.search.setText("abc")
    for n in range(32):
        work.tab_for(second).log.post(Rx(5 + n, b"zzz"))
    dock.refresh()
    assert not dock.table.rows


def test_invalid_options_and_retranslation(work: MainWindow) -> None:
    from protobench.application.settings import monitor
    from protobench.presentation.areas.exchange_dock import ExchangeDock
    from protobench.presentation.areas.quick import Shortcut

    assert not work.ctx.settings.has(monitor.QUICK)
    work.ctx.settings.set(monitor.QUICK, ("bad",))
    assert not work.tab_for(work.sessions.sessions[0]).terminal.buttons.buttons
    with pytest.raises(ValueError):
        Shortcut.unpack("\nhex\nnone\n42")
    for bad in ("0,1", "0,1,0", "bad"):
        work.ctx.settings.set(monitor.COLUMNS, (bad,) * 7)
        dock = ExchangeDock(work.ctx, work)
        assert not dock.view.isColumnHidden(4)
        dock.deleteLater()
    work.ctx.translator.set_language("ru")
    assert work.exchange.byte_mode.currentText() == work.ctx.t("monitor.view.hex")
    assert not work.ctx.translator.missing


@pytest.mark.parametrize("mouse", [False, True])
def test_type_selection(work: MainWindow, mouse: bool) -> None:
    assert work.ctx.discovery and work.ctx.discovery.stop()
    tab = work.tab_for(work.sessions.sessions[0])
    combo = tab.panel.type_combo
    controls = work.exchange.capture
    controls.format.setCurrentIndex(controls.format.findData("pcapng"))
    for i in range(1, combo.count()):
        if mouse:
            combo.showPopup()
            view = combo.view()
            item = view.model().index(i, 0)
            QTest.mouseClick(
                view.viewport(), Qt.MouseButton.LeftButton, pos=view.visualRect(item).center()
            )
        else:
            QTest.keyClick(combo, Qt.Key.Key_Down)
        kind = ChannelKind(combo.itemData(i))
        assert tab.panel.kind == kind
        assert tab.log.channel == kind
        work.exchange.refresh()
        assert (work.ctx.t("monitor.unsupported") in controls.status.text()) == (
            kind in (ChannelKind.SERIAL, ChannelKind.HID, ChannelKind.USB)
        )
        assert tab.terminal.target_row.isHidden() == (kind != ChannelKind.TCP_SERVER)
        if kind == ChannelKind.TCP_CLIENT:
            tab.panel.network_advanced.tls_enabled.setChecked(True)
            assert tab.log.tls
        if kind == ChannelKind.UDP:
            assert not tab.log.tls


def test_strip_reset_and_filter(work: MainWindow) -> None:
    tab = work.tab_for(work.sessions.sessions[0])
    dock = work.exchange
    dock.collapse.click()
    tab.log.post(Rx(1, b"123456"))
    dock.refresh()
    assert dock.counts.text() == work.ctx.t("monitor.counts", tx=0, rx=6)
    tab.terminal.reset.click()
    dock.refresh()
    assert dock.counts.text() == work.ctx.t("monitor.counts", tx=0, rx=0)
    dock._filter("tx", "")
    tab.log.post(Rx(2, b"123456"))
    dock.refresh()
    assert not dock.table.rows
    assert dock.counts.text() == work.ctx.t("monitor.counts", tx=0, rx=6)


@pytest.mark.parametrize("language", ["en", "ru"])
def test_txt_error(
    work: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    from protobench.presentation import messages
    from PySide6.QtWidgets import QFileDialog
    from protobench.domain.transport import ChannelError

    monkeypatch.setattr(messages, "ask", lambda *args, **kwargs: 0)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    work.ctx.translator.set_language(language)
    dock = work.exchange
    controls = dock.capture
    assert controls.choose()
    controls.format.setCurrentIndex(controls.format.findData("txt"))
    controls.start()
    log = work.tab_for(work.sessions.sessions[0]).log
    log.post(ChannelError("channel.error.write_failed", (("detail", "disk offline"),)))
    dock.refresh()
    dock.save.click()
    controls.stop()
    for snapshot in (False, True):
        writer = controls.writers[log.session, "txt", snapshot]
        assert writer.wait(2) and writer.progress.state == "done"
    text = dock.table.cell(dock.table.rows[-1], 4)
    assert "disk offline" in text
    files = list(tmp_path.glob("*.txt"))
    assert len(files) == 2 and all(text in file.read_text(encoding="utf-8") for file in files)


@pytest.mark.parametrize("state", ["active", "io_error"])
def test_capture_status_follows_side_dock_scroll(desktop: Desktop, state: str) -> None:
    from unittest.mock import Mock, patch
    from PySide6.QtWidgets import QScrollArea
    from protobench.application.exchange import Progress, Sink

    window = desktop.owner
    desktop.ctx.translator.set_language("ru")
    dock = window.exchange
    dock.show_tab(0)
    window.dock_host.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
    pages = dock.widget()
    assert isinstance(pages, QScrollArea)
    scroll = pages.horizontalScrollBar()
    sink = Mock(spec=Sink, progress=Progress(state, 3, 1))
    sink.wait.return_value = state == "io_error"
    key = window.sessions.sessions[0].id, "bin", False
    with patch.dict(dock.capture.writers, {key: sink}):
        dock.refresh()
        QApplication.processEvents()

        scroll.setValue(scroll.minimum())
        QApplication.processEvents()
        window._rates()
        status = dock.capture.status
        assert status.isVisible()
        assert not status.visibleRegion().contains(status.contentsRect().center())
        assert window.capture_status.isVisible()
        assert window.capture_status.text() == status.text()
        assert desktop.ctx.t("monitor.state." + state) in window.capture_status.accessibleName()

        scroll.setValue(scroll.maximum())
        QApplication.processEvents()
        window._rates()
        assert status.visibleRegion().boundingRect().contains(status.contentsRect())
        assert not window.capture_status.isVisible()

        scroll.setValue(scroll.maximum() - status.width() // 2)
        QApplication.processEvents()
        window._rates()
        assert 0 < status.visibleRegion().boundingRect().width() < status.contentsRect().width()
        assert window.capture_status.isVisible()


@pytest.mark.parametrize("collapsed", [False, True])
@pytest.mark.parametrize("timeout", [False, True])
@pytest.mark.parametrize("position", ["only", "active", "background"])
def test_capture_final_error(
    work: MainWindow, collapsed: bool, timeout: bool, position: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtCore import QCoreApplication, QEvent
    from shiboken6 import isValid
    from protobench.presentation import messages
    from protobench.application.exchange import Progress, Record

    class Sink:
        progress = Progress("active" if timeout else "io_error", 3, 1)
        finished = not timeout

        def wait(self, timeout: float) -> bool:
            assert 0 <= timeout <= 0.5
            return self.finished

        def stop(self) -> None:
            pass

        def offer(self, record: Record) -> None:
            pass

    session = work.sessions.sessions[0] if position == "only" else work.new_session()
    assert session
    tab = work.tab_for(session)
    work.rename_session(tab.session, "Named channel")
    dock = work.exchange
    dock.restore_panel()
    if collapsed:
        dock.collapse.click()
    sink = Sink()
    dock.capture.writers[tab.session.id, "bin", False] = sink
    if position == "background":
        work.go_to_session(1)
        work.close_session(1)
    else:
        work.close_current_session()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not isValid(tab)
    seen: list[str] = []

    def show(_parent: object, _title: str, text: str, *_args: object, **_kwargs: object) -> None:
        seen.append(text)

    monkeypatch.setattr(messages, "inform", show)
    for state in ["timeout", "io_error"] if timeout else ["io_error"]:
        dock.refresh()
        work._rates()
        label = work.capture_status if collapsed else dock.capture.status
        assert label.isVisible()
        assert "Named channel" in label.text() and "3" in label.text()
        assert work.ctx.t("monitor.fmt.bin") in label.text()
        assert work.ctx.t("monitor.state." + state) in label.text()
        assert label.accessibleName() == label.text()
        dock.capture.menu.actions()[-1].trigger()
        assert work.ctx.t("monitor.state." + state) in seen[-1] and "Named channel" in seen[-1]
        sink.progress = Progress("io_error", 3, 1)
        sink.finished = True


@pytest.mark.parametrize("language", ["en", "ru"])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_send_count_label(work: MainWindow, language: str, theme: str) -> None:
    work.ctx.translator.set_language(language)
    work.ctx.themes.apply(theme)
    t = work.tab_for(work.sessions.sessions[0]).terminal
    assert t.ending.itemText(t.ending.findData("crlf")) == "CRLF"
    name = work.ctx.t("terminal.repeat.count")
    assert len(name.split()) == 2
    assert "8 " in work.ctx.t("monitor.length", n=8)
    for n in (0, 1, 2, 5, 21):
        t.count.setValue(n)
        assert t._count_label.text().rstrip(":") == name
        assert t.count.accessibleName() == name
        assert t.count.value() == n


def test_terminal_defaults_preserve_input_and_do_not_send(work: MainWindow) -> None:
    from protobench.application.settings import monitor

    terminal = work.tab_for(work.sessions.sessions[0]).terminal
    terminal.mode.setCurrentIndex(terminal.mode.findData("text"))
    terminal.line.setText("12 34")
    terminal.period.setValue(333)
    terminal.count.setValue(8)
    terminal.defaults.click()
    assert terminal.line.text() == "12 34"
    assert terminal.mode.currentData() == monitor.MODE.default
    assert terminal.period.value() == monitor.PERIOD.default
    assert terminal.count.value() == monitor.TIMES_SENT.default
    assert not terminal._timer.isActive()
    assert work.exchange.table.rowCount() == 0


def test_exchange_and_capture_defaults_are_separate(work: MainWindow) -> None:
    from protobench.application.settings import monitor

    dock = work.exchange
    dock.restore_panel()
    dock.byte_mode.setCurrentIndex(1)
    dock.clock.setCurrentIndex(1)
    dock.search.setText("no match")
    dock._filter("rx", "")
    work.ctx.settings.set(monitor.SIZE, 5)
    dock.capture.format.setCurrentIndex(1)
    work.tab_for(work.sessions.sessions[0]).log.post(Rx(1, b"abc"))
    from PySide6.QtWidgets import QMenu

    dock._filter_menu()
    menu = QApplication.activePopupWidget()
    assert isinstance(menu, QMenu)
    next(a for a in menu.actions() if a.text() == work.ctx.t("monitor.defaults_view")).trigger()
    menu.close()
    assert dock.table.rowCount() == 1
    assert dock.byte_mode.currentData() == monitor.VIEW.default
    assert dock.clock.currentData() == monitor.CLOCK.default
    assert work.ctx.settings.get(monitor.SIZE) == 5
    dock.capture.reset_defaults.trigger()
    assert work.ctx.settings.get(monitor.SIZE) == monitor.SIZE.default
    assert dock.capture.fmt == monitor.FORMAT.default and not dock.capture.writers
    assert dock.table.rowCount() == 1


def test_defaults_also_restore_next_terminal_without_changing_another_tab(work: MainWindow) -> None:
    from protobench.application.settings import monitor

    original = work.tab_for(work.sessions.sessions[0]).terminal
    second = work.new_session()
    assert second is not None
    other = work.tab_for(second).terminal
    other.mode.setCurrentIndex(other.mode.findData("text"))
    other.period.setValue(456)
    other.count.setValue(3)
    original.defaults.click()
    assert other.period.value() == 456 and other.count.value() == 3
    assert other.mode.currentData() == "text"
    third = work.new_session()
    assert third is not None
    new = work.tab_for(third).terminal
    assert new.mode.currentData() == monitor.MODE.default
    assert new.count.value() == monitor.TIMES_SENT.default
    assert new.period.value() == monitor.PERIOD.default
