"""User paths through saved profiles and the window undo stack."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.presentation import messages
from protobench.application.settings import app_keys
from protobench.domain.devices import ChannelKind
from protobench.presentation.main_window import MainWindow
from protobench.presentation.areas.profiles_window import ProfilesWindow
from protobench.presentation.session_tab import SessionTab


@pytest.fixture
def window(qtbot: QtBot, qapp: QApplication, tmp_path: Path) -> MainWindow:
    ctx = build(qapp, tmp_path / "config.ini")
    ctx.settings.set(app_keys.CONFIRM_EXIT, False)
    result = MainWindow(ctx)
    qtbot.addWidget(result)
    return result


def tab(window: MainWindow) -> SessionTab:
    current = window.tabs.currentWidget()
    assert isinstance(current, SessionTab)
    return current


def test_save_and_restore_draft(window: MainWindow, monkeypatch: pytest.MonkeyPatch) -> None:
    panel = tab(window).panel
    panel.set_kind(ChannelKind.TCP_CLIENT)
    panel.net_port.setValue(5123)
    panel.retry.enabled.setChecked(True)
    panel.retry.initial.setValue(1000)
    manager = ProfilesWindow(window.ctx, window, panel=panel, push=window.push_window)
    monkeypatch.setattr(manager, "ask_name", lambda value: "Test")
    manager.buttons["new"].click()
    assert manager.profiles.count() == 1 and panel.saved is not None
    panel.net_port.setValue(5151)
    assert panel.modified()
    window.save_window_state()
    restored = MainWindow(window.ctx)
    try:
        draft = tab(restored).panel
        assert draft.net_port.value() == 5151 and draft.modified()
        assert draft.retry.enabled.isChecked() and draft.retry.initial.value() == 1000
        assert draft.saved and draft.saved.profile.name == "Test"
    finally:
        restored.shutdown()
    manager.close()


@pytest.mark.parametrize("language", ["ru", "en"])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_manager_actions_and_layout(
    window: MainWindow,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    language: str,
    theme: str,
    tmp_path: Path,
) -> None:
    from PySide6.QtWidgets import QInputDialog
    from protobench.presentation.areas import profiles_window as area
    import json

    window.ctx.settings.set(app_keys.language_key(language), language)
    window.ctx.settings.set(app_keys.THEME, theme)
    panel = tab(window).panel
    manager = ProfilesWindow(window.ctx, window, panel=panel, push=window.push_window)
    qtbot.addWidget(manager)
    manager.show()
    btn = manager.buttons
    btn["new"].click()
    assert manager.notice.text() == window.ctx.t("connection_profiles.setup")
    panel.set_kind(ChannelKind.UDP)
    panel.udp_remote_port.setValue(12345)
    names = iter(("Source", "Copy", "Renamed", "Imported"))
    monkeypatch.setattr(manager, "ask_name", lambda value: next(names))
    btn["new"].click()
    assert manager.profiles.count() == 1 and btn["save"].isEnabled()
    panel.udp_remote_port.setValue(12346)
    btn["save"].click()
    assert not panel.modified()
    source = manager.entries[0]
    btn["duplicate"].click()
    btn["rename"].click()
    assert [e.profile.name for e in manager.entries] == ["Renamed", "Source"]
    manager.search.setText("missing")
    assert not btn["delete"].isEnabled()
    manager.search.setText("Ren")
    btn["delete"].click()
    assert len(manager.entries) == 1
    btn["recover"].click()
    assert len(manager.entries) == 2
    for w, h in ((960, 600), (1920, 1080)):
        manager.resize(w, h)
        QApplication.processEvents()
        assert manager.width() <= w and manager.height() <= h
        for button in btn.values():
            if button.isVisible():
                assert button.width() >= button.minimumSizeHint().width()
    path = tmp_path / "external.json"
    monkeypatch.setattr(area, "choose_json", lambda *args: path)
    protocol = {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": window.ctx.version},
        "commands": [{"id": "read"}],
    }
    path.write_text(json.dumps(protocol))
    btn["attach"].click()
    assert manager.include.isChecked()
    btn["export"].click()
    assert json.loads(path.read_bytes())["protocol"] == protocol
    manager.include.setChecked(False)
    btn["export"].click()
    assert "protocol" not in json.loads(path.read_bytes())
    btn["detach"].click()
    assert not manager.include.isEnabled()
    btn["import"].click()
    assert manager.profiles.count() == 3
    path.write_bytes(b"{bad")
    btn["import"].click()
    assert window.ctx.t("connection_profiles.invalid") in manager.notice.text()
    manager.profiles.setCurrentRow(
        next(i for i, e in enumerate(manager.entries) if e.path == source.path)
    )
    monkeypatch.setattr(QInputDialog, "exec", lambda *args: 1)
    btn["restore"].click()
    assert manager.entries[-1].profile.channel.settings != source.profile.channel.settings
    monkeypatch.setattr(messages, "ask", lambda *args, **kwargs: 0)
    btn["apply"].click()
    assert panel.udp_remote_port.value() == 12345


def test_alias_offer_and_window_history(
    window: MainWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from protobench.application.devices.aliases import AliasRecord, AliasRegistry, Fingerprint
    from protobench.application.connection_profiles import ChannelDraft, ConnectionProfile
    from protobench.domain.devices import DeviceKey
    from protobench.domain.serial import SerialSettings
    from protobench.presentation.areas import profiles_window as area
    from protobench.presentation.connection import devices_window as devices

    path = tmp_path / "external.json"
    key = DeviceKey("path", "COM1")
    record = AliasRecord(ChannelKind.SERIAL, key, "Probe", Fingerprint("COM1"))
    profile = ConnectionProfile(
        "Bench", ChannelDraft(SerialSettings(port="COM1"), device=key), record
    )
    files = window.ctx.connection_files
    files.export(path, profile)
    book = window.ctx.aliases
    assert book
    panel = tab(window).panel
    manager = ProfilesWindow(window.ctx, window, panel=panel, push=window.push_window)
    qtbot.addWidget(manager)
    monkeypatch.setattr(area, "choose_json", lambda *args: path)
    monkeypatch.setattr(devices, "choose_json", lambda *args: path)
    monkeypatch.setattr(messages, "ask", lambda *args, **kwargs: 0)
    manager.buttons["import"].click()
    assert book.registry == AliasRegistry([record])
    manager.buttons["apply"].click()
    assert panel.draft() == profile.channel
    window.sessions.add()
    assert not tab(window).history.can_undo()
    window.actions_["edit_undo"].trigger()
    assert not book.registry
    window.actions_["edit_undo"].trigger()
    assert files.list_profiles() == ([], 0)
    window.actions_["edit_redo"].trigger()
    window.actions_["edit_redo"].trigger()
    dialog = devices.DevicesWindow(window.ctx, book, window, push=window.push_window)
    qtbot.addWidget(dialog)
    dialog.export_button.click()
    from dataclasses import replace

    explicit = replace(record, entry_id=record.portable_id)
    assert files.read_aliases(path) == (AliasRegistry([explicit]), False)
    cell = dialog.table.item(0, 1)
    assert cell
    cell.setText("New")
    dialog.import_button.click()
    assert book.registry.records()[0].alias == "New"
    monkeypatch.setattr(messages, "ask", lambda *args, **kwargs: 1)
    dialog.import_button.click()
    assert book.registry == AliasRegistry([explicit])
    window.actions_["edit_undo"].trigger()
    assert book.registry.records()[0].alias == "New"
    path.write_bytes(b"{}")
    dialog.import_button.click()
    assert "$" in dialog.error.text()
    initial = dialog.error.text()
    language = "en" if window.ctx.translator.language == "ru" else "ru"
    window.ctx.translator.set_language(language)
    assert "$" in dialog.error.text() and dialog.error.text() != initial


def test_worker_policy_and_reconnect_action(window: MainWindow, qtbot: QtBot) -> None:
    from protobench.domain.transport import ChannelState
    import socket

    panel = tab(window).panel
    panel.set_kind(ChannelKind.TCP_CLIENT)
    session = panel.channel
    assert session
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        server.settimeout(3)
        panel.net_host.setText("127.0.0.1")
        panel.net_port.setValue(server.getsockname()[1])
        panel.retry.enabled.setChecked(True)
        panel.retry.initial.setValue(75)
        panel.retry.maximum.setValue(90)
        panel.connect_button.click()
        try:
            qtbot.waitUntil(lambda: session.state == ChannelState.OPEN)
            assert window.ctx.channel_kinds
            assert window.ctx.channel_kinds.policy(session.session_id) == panel.retry.value()
            with server.accept()[0]:
                window.actions_["session_reconnect"].trigger()
                qtbot.waitUntil(lambda: session.state == ChannelState.OPEN)
                server.accept()[0].close()
                qtbot.waitUntil(lambda: session.state == ChannelState.RECONNECTING)
                qtbot.waitUntil(lambda: session.state == ChannelState.OPEN)
                server.accept()[0].close()
        finally:
            session.close()
            qtbot.waitUntil(lambda: session.state == ChannelState.CLOSED)


def test_per_session_restoration_after_move_and_corruption(window: MainWindow) -> None:
    first = tab(window).panel
    first.set_kind(ChannelKind.TCP_SERVER)
    first.net_port.setValue(1234)
    first.retry.enabled.setChecked(True)
    first.retry.initial.setValue(2000)
    first.network_advanced.tls_password.setText("private")
    window.sessions.add()
    second = tab(window).panel
    second.set_kind(ChannelKind.UDP)
    second.udp_remote_port.setValue(4321)
    window.sessions.move(1, 0)
    window.save_window_state()
    assert b"private" not in window.ctx.settings_path.read_bytes()
    restored = MainWindow(window.ctx)
    try:
        restored.sessions.select(0)
        assert tab(restored).panel.udp_remote_port.value() == 4321
        restored.sessions.select(1)
        assert tab(restored).panel.net_port.value() == 1234
        assert tab(restored).panel.retry.initial.value() == 2000
        assert tab(restored).panel.retry.enabled.isChecked()
    finally:
        restored.shutdown()
    window.ctx.settings.set(app_keys.SESSION_DRAFTS[1], "{}")
    broken = MainWindow(window.ctx)
    try:
        broken.sessions.select(1)
        assert tab(broken).panel.kind is None
    finally:
        broken.shutdown()


def test_dialog_history_with_an_existing_session_edit(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtGui import QAction

    panel = tab(window).panel
    panel.set_kind(ChannelKind.TCP_CLIENT)
    window.rename_session(tab(window).session, "New session")

    def run(manager: ProfilesWindow) -> int:
        monkeypatch.setattr(manager, "ask_name", lambda value: "Probe")
        manager.buttons["new"].click()
        assert len(manager.entries) == 1
        undo = manager.findChild(QAction, "window_edit_undo")
        redo = manager.findChild(QAction, "window_edit_redo")
        assert undo and redo
        undo.trigger()
        assert len(manager.entries) == 0
        assert tab(window).session.name == "New session"
        redo.trigger()
        assert len(manager.entries) == 1
        return 1

    monkeypatch.setattr(ProfilesWindow, "exec", run)
    window.open_profiles()
    assert len(window.ctx.connection_files.list_profiles()[0]) == 1


def test_declined_alias_stays_as_a_local_hint(
    window: MainWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from protobench.application.devices.aliases import AliasRecord, Fingerprint
    from protobench.application.connection_profiles import ChannelDraft, ConnectionProfile
    from protobench.domain.devices import DeviceKey
    from protobench.domain.serial import SerialSettings
    from protobench.presentation.areas import profiles_window as area

    panel = tab(window).panel
    path = tmp_path / "hint.json"
    key = DeviceKey("serial", "usb:0403:1234:ABC")
    record = AliasRecord(ChannelKind.SERIAL, key, "My Probe", Fingerprint("COM2"))
    profile = ConnectionProfile("Lab", ChannelDraft(SerialSettings(), device=key), record)
    window.ctx.connection_files.export(path, profile)
    monkeypatch.setattr(area, "choose_json", lambda *args: path)
    monkeypatch.setattr(messages, "ask", lambda *args, **kwargs: 1)
    manager = ProfilesWindow(window.ctx, window, panel=panel, push=window.push_window)
    qtbot.addWidget(manager)
    manager.buttons["import"].click()
    manager.buttons["apply"].click()
    assert window.ctx.aliases and not window.ctx.aliases.registry
    assert "My Probe" in panel.profile_name.text()
    assert not panel.connect_button.isEnabled()
    assert panel.draft() == profile.channel


@pytest.mark.parametrize("seed", [11, 78, 108])
def test_profile_editor_chaos(
    window: MainWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, seed: int
) -> None:
    """No stale selection writes, uncaught errors, malformed saves or stray files."""
    import random
    from protobench.presentation.areas import profiles_window as area

    cwd = tmp_path / "work"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    source = tmp_path / "external.json"
    original = b'{"unexpected":true}'
    source.write_bytes(original)
    monkeypatch.setattr(area, "choose_json", lambda *args: source)
    panel = tab(window).panel
    panel.set_kind(ChannelKind.TCP_CLIENT)
    manager = ProfilesWindow(window.ctx, window, panel=panel, push=window.push_window)
    qtbot.addWidget(manager)
    rng = random.Random(seed)
    trace: list[str] = []
    monkeypatch.setattr(
        manager,
        "ask_name",
        lambda value: rng.choice(("", "Mixed", "mixed", "../probe", str(len(trace)))),
    )
    for _ in range(24):
        action = rng.choice(
            (
                "new",
                "new",
                "delete",
                "recover",
                "duplicate",
                "rename",
                "attach",
                "import",
                "save",
                "filter",
            )
        )
        trace.append(action)
        if action == "filter":
            manager.search.setText(rng.choice(("", "unknown", "Mix")))
        else:
            manager.buttons[action].click()
        entries, errors = window.ctx.connection_files.list_profiles()
        assert errors == 0 and len({p.profile.name.casefold() for p in entries}) == len(entries), (
            trace
        )
        assert source.read_bytes() == original and not list(cwd.iterdir()), trace


def test_saved_profile_uses_latest_device_name_on_export(
    window: MainWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from protobench.application.devices.aliases import Fingerprint
    from protobench.presentation.areas import profiles_window as area

    panel = tab(window).panel
    panel.set_kind(ChannelKind.TCP_CLIENT)
    panel.net_host.setText("test.local")
    draft = panel.draft()
    assert draft and draft.device and window.ctx.aliases
    book = window.ctx.aliases
    book.rename(draft.kind, draft.device, "Old", Fingerprint(), 1)
    manager = ProfilesWindow(window.ctx, window, panel=panel, push=window.push_window)
    qtbot.addWidget(manager)
    monkeypatch.setattr(manager, "ask_name", lambda value: "Bench")
    manager.buttons["new"].click()
    import json

    assert panel.saved
    saved = panel.saved.path
    doc = json.loads(saved.read_bytes())
    doc["alias"]["vendor"] = {"family": "Power"}
    saved.write_text(json.dumps(doc))
    manager.reload(saved)
    book.rename(draft.kind, draft.device, "Current", Fingerprint(), 2)
    path = tmp_path / "profile.json"
    monkeypatch.setattr(area, "choose_json", lambda *args: path)
    manager.buttons["export"].click()
    profile, _ = window.ctx.connection_files.read(path)
    assert profile.alias and profile.alias.alias == "Current"
    assert json.loads(path.read_bytes())["alias"]["vendor"] == {"family": "Power"}
    assert panel.saved and panel.saved.profile.alias and panel.saved.profile.alias.alias == "Old"


def test_mixed_history_order(window: MainWindow, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtGui import QAction

    session = tab(window).session
    original = session.name
    window.rename_session(session, "Renamed")
    tab(window).panel.set_kind(ChannelKind.TCP_CLIENT)

    def run(manager: ProfilesWindow) -> int:
        monkeypatch.setattr(manager, "ask_name", lambda value: "Lab")
        undo = manager.findChild(QAction, "window_edit_undo")
        assert undo
        undo.trigger()
        assert session.name == "Renamed"
        manager.buttons["new"].click()
        return 1

    monkeypatch.setattr(ProfilesWindow, "exec", run)
    window.open_profiles()
    names = window.ctx.connection_files.list_profiles
    undo, redo = window.actions_["edit_undo"], window.actions_["edit_redo"]
    undo.trigger()
    assert session.name == "Renamed" and not names()[0]
    assert undo.isEnabled() and redo.isEnabled()
    undo.trigger()
    assert session.name == original and not undo.isEnabled()
    redo.trigger()
    assert session.name == "Renamed" and not names()[0]
    redo.trigger()
    assert names()[0] and not redo.isEnabled()


@pytest.mark.parametrize("kind", [ChannelKind.TCP_CLIENT, ChannelKind.UDP])
def test_optional_device_resolves_target_and_stays_clean(
    window: MainWindow, kind: ChannelKind
) -> None:
    from protobench.application.connection_profiles import ChannelDraft, ConnectionProfile
    from protobench.domain.network import TcpSettings, UdpSettings

    panel = tab(window).panel
    settings = (
        TcpSettings(host="lab.local", port=5102)
        if kind == ChannelKind.TCP_CLIENT
        else UdpSettings(remote_host="lab.local", remote_port=5102)
    )
    profile = ConnectionProfile("Lab", ChannelDraft(settings))
    files = window.ctx.connection_files
    files.change(files.new_path(), None, profile)
    entries, _ = files.list_profiles()
    panel.set_profiles(entries)
    panel.set_kind(kind)
    key = profile.channel.default_key()
    assert key and any(row.key == key for row in panel.entries())
    panel.apply_draft(entries[0].profile.channel, entries[0])
    assert not panel.modified()
    current = panel.current_entry()
    assert current and panel.matching_profiles(current) == ("Lab",)
    port = panel.net_port if kind == ChannelKind.TCP_CLIENT else panel.udp_remote_port
    port.setValue(5103)
    assert panel.modified()
    port.setValue(5102)
    assert not panel.modified()


@pytest.mark.parametrize("kind", [ChannelKind.TCP_CLIENT, ChannelKind.UDP])
def test_terminal_opens_profile_and_exchanges_in_active_session(
    window: MainWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, kind: ChannelKind
) -> None:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QDialog
    from protobench.application.connection_profiles import ChannelDraft, ConnectionProfile, Retry
    from protobench.domain.network import TcpSettings, UdpSettings
    from protobench.domain.simulator import Echo
    from protobench.domain.transport import ChannelState
    from protobench.infrastructure.simulator_net import tcp_server, udp_server

    def choose(manager: ProfilesWindow) -> int:
        QTimer.singleShot(0, manager, manager.buttons["apply"].click)
        QTimer.singleShot(5000, manager, manager.reject)
        return QDialog.exec(manager)

    monkeypatch.setattr(ProfilesWindow, "exec", choose)
    simulator = tcp_server if kind == ChannelKind.TCP_CLIENT else udp_server
    with simulator(Echo()) as server:
        settings = (
            TcpSettings(port=server.port, auto_reconnect=True)
            if kind == ChannelKind.TCP_CLIENT
            else UdpSettings(bind_port=0, remote_port=server.port)
        )
        profile = ConnectionProfile("Echo", ChannelDraft(settings, Retry(True, 125, 500)))
        files = window.ctx.connection_files
        files.change(files.new_path(), None, profile)
        window.show()
        first = tab(window)
        assert first.open_profile.isVisible() and first.terminal.isVisible()
        first.open_profile.click()
        panel = first.panel
        assert panel.saved and panel.saved.profile == profile
        assert not first.card.isVisible() and not panel.modified()
        assert first.log.channel == kind and not first.log.tls
        assert panel.channel and panel.channel.state == ChannelState.CLOSED
        panel.connect_button.click()
        try:
            first.terminal.line.setText("A5 00 FF")
            qtbot.waitUntil(first.terminal.send.isEnabled, timeout=5000)
            assert (
                window.ctx.channel_kinds
                and window.ctx.channel_kinds.policy(panel.channel.session_id)
                == profile.channel.retry
            )
            first.terminal.send.click()
            assert server.poll(3)
            dock = window.exchange
            qtbot.waitUntil(
                lambda: any(row.direction == "rx" for row in dock.table.rows), timeout=5000
            )
            packets = [row for row in dock.table.rows if row.direction in ("rx", "tx")]
            assert [p.raw for p in packets] == [b"\xa5\x00\xff"] * 2
            assert all(p.channel == kind and not p.tls for p in packets)
            assert window.new_session()
            assert dock.selected() == [tab(window).log] and tab(window).panel.saved is None
            window.go_to_session(1)
            assert dock.selected() == [first.log] and not panel.modified()
        finally:
            window.close()
