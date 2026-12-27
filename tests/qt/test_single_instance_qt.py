"""Qt tests for local single-instance transport and MainWindow handling."""

from __future__ import annotations

import argparse
import os
import sys
import socket
import struct
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from protobench import app as app_module
from protobench.application.protocol_editor import Draft
from protobench.application.settings import app_keys as keys
from protobench.application.transport.session import ChannelSession
from protobench.infrastructure.single_instance import (
    SocketEndpoint,
    endpoint_for,
    ensure_private_dir,
    is_posix,
    make_open_session_request,
)
from protobench.presentation import messages
from protobench.presentation.main_window import MainWindow
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt


@pytest.fixture
def endpoint(tmp_path: Path) -> SocketEndpoint:
    return endpoint_for(tmp_path / "ipc.ini")


@pytest.fixture
def clean_servers() -> Any:
    servers: list[app_module.SingleInstanceServer] = []
    raw_sockets: list[QLocalSocket] = []

    class Factory:
        def server(self, ep: SocketEndpoint, **kwargs: Any) -> app_module.SingleInstanceServer:
            srv = app_module.SingleInstanceServer(ep, **kwargs)
            servers.append(srv)
            return srv

        def client(self) -> QLocalSocket:
            sock = QLocalSocket()
            raw_sockets.append(sock)
            return sock

    yield Factory()
    for srv in servers:
        srv.close()
        srv.deleteLater()
    for sock in raw_sockets:
        sock.abort()
        sock.close()
        sock.deleteLater()


@pytest.fixture
def window(
    qtbot: QtBot, ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> Iterator[MainWindow]:
    monkeypatch.setattr(messages, "ask", lambda *_a, **_k: 0)
    monkeypatch.setattr(messages, "inform", lambda *_a, **_k: None)
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    win.show()
    yield win
    win.shutdown()
    win.hide()


def _endpoint_for_ep(ep: SocketEndpoint) -> Path:
    assert ep.path is not None
    return ep.path


def test_server_start_close_and_second_bind(
    qtbot: QtBot, endpoint: SocketEndpoint, clean_servers: Any
) -> None:
    srv1 = clean_servers.server(endpoint)
    assert srv1.start() is True
    assert srv1.is_listening
    assert srv1.start() is False  # idempotent while running
    path = endpoint.path
    assert path is None or path.exists()

    srv2 = clean_servers.server(endpoint)
    assert srv2.start() is False  # live server is never stolen
    assert srv1.is_listening
    assert not srv2.is_listening

    received: list[dict[str, Any]] = []
    srv1.request_received.connect(received.append)
    req = make_open_session_request([])
    assert app_module.forward_request(endpoint.name, req) is True
    qtbot.waitUntil(lambda: len(received) == 1, timeout=2000)
    assert received == [{"type": "open_session", "files": []}]
    srv1.close()
    assert path is None or not path.exists()
    assert not srv1.is_listening
    srv1.close()  # idempotent close

    srv3 = clean_servers.server(endpoint)
    assert srv3.start() is True
    srv3.close()
    assert path is None or not path.exists()


@pytest.mark.skipif(not is_posix(), reason="POSIX socket paths only")
def test_stale_socket_removed_but_regular_file_and_symlink_kept(
    tmp_path: Path, clean_servers: Any
) -> None:
    unix_family = getattr(socket, "AF_UNIX", None)
    assert unix_family is not None
    raw = socket.socket(unix_family, socket.SOCK_STREAM)
    stale_path = tmp_path / "stale.sock"
    raw.bind(str(stale_path))
    raw.close()
    ep_stale = SocketEndpoint(name=str(stale_path), path=stale_path)
    srv = clean_servers.server(ep_stale)
    assert srv.start() is True
    srv.close()
    assert not stale_path.exists()

    regular = tmp_path / "regular.sock"
    regular.write_text("do not unlink")
    ep_reg = SocketEndpoint(name=str(regular), path=regular)
    srv_reg = clean_servers.server(ep_reg)
    assert srv_reg.start() is False
    assert regular.read_text() == "do not unlink"

    target = tmp_path / "target.txt"
    target.write_text("safe")
    link = tmp_path / "link.sock"
    link.symlink_to(target)
    ep_link = SocketEndpoint(name=str(link), path=link)
    srv_link = clean_servers.server(ep_link)
    assert srv_link.start() is False
    assert link.is_symlink() and target.read_text() == "safe"


@pytest.mark.skipif(not is_posix(), reason="POSIX socket paths only")
def test_socket_parent_dir_rejected_when_symlink(tmp_path: Path, clean_servers: Any) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir(mode=0o700)
    link_dir = tmp_path / "linkdir"
    link_dir.symlink_to(real_dir, target_is_directory=True)
    ep = SocketEndpoint(name=str(link_dir / "s.sock"), path=link_dir / "s.sock")
    srv = clean_servers.server(ep)
    assert srv.start() is False
    assert not (real_dir / "s.sock").exists()


def test_concurrent_clients_and_queued_signal(
    qtbot: QtBot, endpoint: SocketEndpoint, clean_servers: Any
) -> None:
    srv = clean_servers.server(endpoint)
    assert srv.start() is True
    hits: list[dict[str, Any]] = []

    class Receiver:
        def on_msg(self, msg: object) -> None:
            if isinstance(msg, dict):
                hits.append(dict(msg))

    receiver = Receiver()
    srv.request_received.connect(receiver.on_msg, Qt.ConnectionType.QueuedConnection)
    total = 12
    pending = [
        app_module.forward_request(endpoint.name, make_open_session_request([]))
        for _ in range(total)
    ]
    assert all(pending)
    qtbot.waitUntil(lambda: len(hits) == total, timeout=2000)
    assert srv.pending_count == 0 or srv.pending_count <= 32


def test_slow_trickle_closed_by_timer(
    qtbot: QtBot, endpoint: SocketEndpoint, clean_servers: Any
) -> None:
    srv = clean_servers.server(endpoint, client_timeout_ms=120)
    assert srv.start() is True
    received: list[object] = []
    srv.request_received.connect(received.append)
    peer = clean_servers.client()
    peer.connectToServer(endpoint.name)
    assert peer.waitForConnected(1000)
    peer.write(b"\x00\x00")  # partial 4-byte length prefix only
    peer.flush()
    qtbot.waitUntil(lambda: srv.pending_count >= 1, timeout=1000)
    qtbot.waitUntil(lambda: srv.pending_count == 0, timeout=2000)
    assert received == []
    assert srv.is_listening


def test_max_pending_connections_cap(
    qtbot: QtBot, endpoint: SocketEndpoint, clean_servers: Any
) -> None:
    srv = clean_servers.server(endpoint, max_connections=6, client_timeout_ms=30_000)
    assert srv.start() is True
    clients = []
    for _ in range(20):
        c = clean_servers.client()
        c.connectToServer(endpoint.name)
        clients.append(c)
    qtbot.waitUntil(lambda: srv.pending_count > 0, timeout=1000)
    qtbot.wait(150)
    assert 0 < srv.pending_count <= 6


def test_garbage_and_oversize_flood_keeps_heartbeat_alive(
    qtbot: QtBot, endpoint: SocketEndpoint, clean_servers: Any
) -> None:
    srv = clean_servers.server(endpoint, client_timeout_ms=300)
    assert srv.start() is True
    received: list[object] = []
    srv.request_received.connect(received.append)

    beats: list[float] = []
    heartbeat = QTimer()
    heartbeat.setInterval(5)
    heartbeat.timeout.connect(lambda: beats.append(time.monotonic()))
    heartbeat.start()

    clients: list[QLocalSocket] = []
    payloads = [
        struct.pack(">I", 0xFFFFFFFF) + b"xx",
        b"\x00\x01\x00\x00" + b"a" * 256,  # 65536+ declared or huge
        struct.pack(">I", 32) + b"\xff\xfe" * 16,  # invalid utf-8
        struct.pack(">I", 20) + b'{"type":"evil"}',  # schema reject (len may mismatch -> timeout)
        b"garbage",
    ]
    for _i in range(64):
        c = clean_servers.client()
        c.connectToServer(endpoint.name)
        clients.append(c)
    qtbot.waitUntil(lambda: srv.pending_count > 0, timeout=1000)
    for i, c in enumerate(clients):
        if c.state() == QLocalSocket.LocalSocketState.ConnectedState:
            c.write(payloads[i % len(payloads)])
            c.flush()
        qtbot.wait(2)
    qtbot.waitUntil(lambda: len(beats) >= 10, timeout=2000)
    qtbot.wait(60)
    heartbeat.stop()
    gaps = [b - a for a, b in zip(beats, beats[1:], strict=False)]
    max_gap_ms = max(gaps) * 1000 if gaps else 0.0
    qtbot.waitUntil(lambda: srv.pending_count == 0, timeout=2000)
    assert max_gap_ms < 200.0
    assert received == []
    assert srv.is_listening
    assert (
        app_module.forward_request(endpoint.name, make_open_session_request([]), timeout_ms=1000)
        is True
    )


@pytest.mark.skipif(not is_posix(), reason="POSIX socket paths only")
def test_inode_guard_never_unlinks_replacement(
    endpoint: SocketEndpoint, clean_servers: Any
) -> None:
    srv = clean_servers.server(endpoint)
    assert srv.start() is True
    path = _endpoint_for_ep(endpoint)
    os.unlink(path)
    path.write_text("replacement")
    srv.close()
    assert path.read_text() == "replacement"


def test_forward_request_error_paths(qtbot: QtBot, tmp_path: Path, clean_servers: Any) -> None:
    missing = endpoint_for(tmp_path / "missing.ini").name
    assert app_module.forward_request(missing, make_open_session_request([])) is False
    assert app_module.probe_local_server(missing, 100) is False
    assert app_module.forward_request(missing, {"type": "nope"}) is False  # invalid schema

    listener = QLocalServer()
    target = endpoint_for(tmp_path / "fake.ini")
    if target.path is not None:
        ensure_private_dir(target.path.parent)
    pipe_path = target.name
    assert listener.listen(pipe_path)
    try:
        # Listener never answers -> client times out cleanly within budget.
        t0 = time.monotonic()
        assert (
            app_module.forward_request(pipe_path, make_open_session_request([]), timeout_ms=250)
            is False
        )
        assert time.monotonic() - t0 < 2.0
    finally:
        listener.close()
        listener.deleteLater()
        QLocalServer.removeServer(pipe_path)

    # Peers that close immediately or send hostile acks cause clean False results.
    no_body = b'{"type":"ack","ok":false}'
    partial_body = b'{"type":"ack"'
    for script in (
        b"",
        struct.pack(">I", 999_999),
        struct.pack(">I", 20) + b'{"type":"ack",',
        struct.pack(">I", len(no_body)) + no_body,
        struct.pack(">I", 40) + partial_body,
    ):
        srv = QLocalServer()
        p = tmp_path / f"script-{len(script)}-{abs(hash(script)) % 9999}.sock"
        ep = endpoint_for(p)
        assert srv.listen(ep.name)

        def feed(sock: QLocalSocket, data: bytes = script) -> None:
            if data:
                sock.write(data)
                sock.flush()
            sock.disconnectFromServer()

        srv.newConnection.connect(
            lambda s=srv, f=feed: [f(s.nextPendingConnection()) for _ in range(1)]
        )
        try:
            assert (
                app_module.forward_request(ep.name, make_open_session_request([]), timeout_ms=600)
                is False
            )
        finally:
            srv.close()
            srv.deleteLater()
            QLocalServer.removeServer(ep.name)


def test_main_window_forwarded_open_session_and_files(
    qtbot: QtBot, window: MainWindow, ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    opens: list[str] = []
    monkeypatch.setattr(ChannelSession, "open", lambda self: opens.append("open"))
    first_session = window.sessions.sessions[0]
    first_tab = window.tab_for(first_session)
    draft_before = first_tab.protocol.draft
    dirty_before = first_tab.protocol.dirty

    calls = {"raise": 0, "activate": 0}
    monkeypatch.setattr(window, "raise_", lambda: calls.__setitem__("raise", calls["raise"] + 1))
    monkeypatch.setattr(
        window,
        "activateWindow",
        lambda: calls.__setitem__("activate", calls["activate"] + 1),
    )
    window.showMinimized()

    ep = endpoint_for(ui_ctx.settings_path)
    sock_name = ep.name
    srv = app_module.SingleInstanceServer(ep)
    assert srv.start() is True
    srv.request_received.connect(window.handle_forwarded_launch, Qt.ConnectionType.QueuedConnection)
    try:
        n0 = len(window.sessions.sessions)
        assert app_module.forward_request(sock_name, make_open_session_request([])) is True
        qtbot.waitUntil(lambda: len(window.sessions.sessions) == n0 + 1, timeout=2000)
        assert window.sessions.sessions[0] is first_session
        assert window.tab_for(first_session).protocol.draft is draft_before
        assert first_tab.protocol.dirty == dirty_before
        assert calls["raise"] >= 1 and calls["activate"] >= 1
        assert not window.isMinimized()

        proto_path = Path(ui_ctx.settings_path).parent / "forwarded.json"
        ui_ctx.protocol_files().save(Draft.new("Forwarded protocol", "0.1.0.0"), proto_path, None)
        before_files = len(window.sessions.sessions)
        assert (
            app_module.forward_request(sock_name, make_open_session_request([proto_path])) is True
        )
        qtbot.waitUntil(lambda: len(window.sessions.sessions) == before_files + 1, timeout=2000)
        assert (
            window.tab_for(window.sessions.sessions[-1]).protocol.filename == proto_path.resolve()
        )
        assert opens == []  # channels never auto-opened on forwarded sessions

        before_bad = len(window.sessions.sessions)
        window.handle_forwarded_launch(
            {
                "type": "open_session",
                "files": [str(Path(ui_ctx.settings_path).parent / "missing-file.json")],
            }
        )
        assert len(window.sessions.sessions) == before_bad

        count_now = len(window.sessions.sessions)
        window.handle_forwarded_launch({"type": "activate", "files": []})
        assert len(window.sessions.sessions) == count_now
        monkeypatch.setattr(window, "new_session", lambda: None)
        warnings: list[str] = []
        monkeypatch.setattr(window, "show_status", lambda found: warnings.append(found.code))
        window.handle_forwarded_launch({"type": "open_session", "files": []})
        assert warnings == ["single_instance.session_limit"]
        assert len(window.sessions.sessions) == count_now

        def broken_sync() -> Any:
            raise RuntimeError("sync")

        monkeypatch.setattr(ui_ctx.settings, "sync", broken_sync)
        window.handle_forwarded_launch({"type": "activate", "files": []})
    finally:
        srv.close()
        srv.deleteLater()


def test_run_forwards_second_instance_without_window_and_check_start_isolated(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ini = tmp_path / "shared.ini"
    ep = endpoint_for(ini)
    srv = app_module.SingleInstanceServer(ep)
    assert srv.start() is True
    received: list[object] = []
    srv.request_received.connect(received.append)
    monkeypatch.setattr(app_module, "endpoint_for", lambda p: ep)
    real_splash = app_module.make_splash
    monkeypatch.setattr(
        app_module, "make_splash", lambda *_a: (_ for _ in ()).throw(AssertionError("splash"))
    )
    args = argparse.Namespace(settings_file=ini, check_start=False, version=False, files=[])
    assert app_module.run(args, time.perf_counter()) == 0
    qtbot.waitUntil(lambda: len(received) == 1, timeout=2000)
    assert app_module.main(["--version", "--settings-file", str(ini)]) == 0
    capsys.readouterr()

    # The active profile can still be missing before its first settings sync.
    monkeypatch.setattr(app_module, "make_splash", real_splash)
    check_args = argparse.Namespace(settings_file=ini, check_start=True, version=False, files=[])
    assert app_module.run(check_args, time.perf_counter()) == 0
    out = capsys.readouterr().out
    assert "CHECK-START OK" in out
    assert len(received) == 1
    assert not ini.exists()
    assert srv.is_listening
    srv.close()
    srv.deleteLater()
    assert ep.path is None or not ep.path.exists()


def test_run_sequential_interactive_calls_clean_up_server(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from protobench.presentation import messages as msg

    monkeypatch.setattr(msg, "ask", lambda *_a, **_k: 0)
    monkeypatch.setattr(msg, "inform", lambda *_a, **_k: None)
    ini = tmp_path / "seq.ini"
    ep = endpoint_for(ini)
    monkeypatch.setattr(app_module, "endpoint_for", lambda p: ep)
    monkeypatch.setattr(QApplication, "exec", lambda _self: 0)
    args = argparse.Namespace(settings_file=ini, check_start=False, version=False, files=[])
    assert app_module.run(args, time.perf_counter()) == 0
    assert ep.path is None or not ep.path.exists()
    assert app_module.run(args, time.perf_counter()) == 0
    assert ep.path is None or not ep.path.exists()


@pytest.mark.skipif(not is_posix(), reason="POSIX socket paths only")
def test_stale_probe_keeps_a_replacement_socket(
    endpoint: SocketEndpoint, monkeypatch: pytest.MonkeyPatch, clean_servers: Any
) -> None:
    path = _endpoint_for_ep(endpoint)
    ensure_private_dir(path.parent)
    other = path.with_suffix(".replacement")
    unix_family = getattr(socket, "AF_UNIX", None)
    assert unix_family is not None
    with socket.socket(unix_family) as stale:
        stale.bind(str(path))
    with socket.socket(unix_family) as replacement:
        replacement.bind(str(other))
        expected = other.stat().st_ino

        def replace_during_probe(_name: str, _timeout_ms: int) -> bool:
            other.replace(path)
            return False

        try:
            monkeypatch.setattr(app_module, "probe_local_server", replace_during_probe)
            server = clean_servers.server(endpoint)
            assert not server.start()
            assert path.stat().st_ino == expected
        finally:
            path.unlink(missing_ok=True)
            other.unlink(missing_ok=True)


def test_missing_ack_does_not_replay_or_build_ui(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clean_servers: Any,
) -> None:
    ini = tmp_path / "busy.ini"
    server = clean_servers.server(endpoint_for(ini))
    assert server.start()
    sent: list[str] = []

    def no_ack(name: str, *_a: object, **_kw: object) -> bool:
        sent.append(name)
        return False

    monkeypatch.setattr(app_module, "forward_request", no_ack)
    monkeypatch.setattr(app_module, "make_splash", lambda *_: pytest.fail("losing client built UI"))
    args = app_module.parse_args(["--settings-file", str(ini)])
    assert app_module.run(args, time.perf_counter()) == 2
    assert sent == [endpoint_for(ini).name]
    assert not ini.exists()


def test_initial_protocol_file_is_delivered_once_after_paint(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ui_ctx: UiContext,
) -> None:
    ini = tmp_path / "main.ini"
    protocol = tmp_path / "initial.json"
    ui_ctx.protocol_files().save(Draft.new("First", "0.1.0.0"), protocol, None)
    events: list[str] = []

    class Recorded(MainWindow):
        def __init__(self, ctx: UiContext) -> None:
            super().__init__(ctx)
            self.first_painted.connect(self.painted)

        def painted(self) -> None:
            events.append("painted")
            QTimer.singleShot(200, self, lambda: QApplication.exit(0))

        def handle_forwarded_launch(self, request: dict[str, Any]) -> None:
            events.append("launch")
            super().handle_forwarded_launch(request)
            tab = self.tab_for(self.sessions.sessions[-1])
            assert tab.protocol.filename == protocol.resolve()

    monkeypatch.setattr(app_module, "MainWindow", Recorded)
    args = app_module.parse_args(["--settings-file", str(ini), str(protocol)])
    assert app_module.run(args, time.perf_counter()) == 0
    assert events == ["painted", "launch"]


def test_check_start_reads_profile_without_writing_it(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ini = tmp_path / "live.ini"
    original = b'[ui]\nlanguage="en"\n'
    ini.write_bytes(original)
    seen: list[str | None] = []
    build = app_module.build

    def checked_build(app: QApplication, path: Path) -> UiContext:
        seen.append(app_module.splash_choices(path)[0])
        return build(app, path)

    monkeypatch.setattr(app_module, "build", checked_build)
    args = app_module.parse_args(["--check-start", "--settings-file", str(ini)])
    assert app_module.run(args, time.perf_counter()) == 0
    assert seen == ["en"]
    assert ini.read_bytes() == original


def test_new_check_snapshot_preserves_existing_file_and_cleans_up(tmp_path: Path) -> None:
    target = tmp_path / "new" / "profile.ini"
    first = b'[ui]\nlanguage="en"\n'
    app_module._publish_new_profile(target, first)
    assert target.read_bytes() == first
    app_module._publish_new_profile(target, b'[ui]\nlanguage="ru"\n')
    assert target.read_bytes() == first
    assert list(target.parent.iterdir()) == [target]


def test_error_translator(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Localized client errors: Russian from stored profile and English default.
    ru_ini = tmp_path / "ru.ini"
    ru_ini.write_text('[ui]\nlanguage="ru"\n', encoding="utf-8")
    assert app_module._report_single_instance_error(ru_ini, "single_instance.forward_failed") == 2
    ru_err = capsys.readouterr().err
    assert "ProtoBench" in ru_err and "Traceback" not in ru_err and "\u0451" not in ru_err

    en_ini = tmp_path / "en.ini"
    en_ini.write_text('[ui]\nlanguage="en"\n', encoding="utf-8")
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(os, "write", lambda fd, data: len(data))
    assert app_module._report_single_instance_error(en_ini, "single_instance.listen_failed") == 2

    def unavailable(_fd: int, _data: bytes) -> int:
        raise OSError("no console")

    monkeypatch.setattr(os, "write", unavailable)
    assert app_module._report_single_instance_error(en_ini, "single_instance.listen_failed") == 2

    class BrokenStream:
        def write(self, _text: str) -> None:
            raise OSError("stream closed")

    monkeypatch.setattr(sys, "stderr", BrokenStream())
    assert app_module._report_single_instance_error(en_ini, "single_instance.listen_failed") == 2
