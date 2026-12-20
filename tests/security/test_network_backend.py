"""Security cases of the network backends: fail-closed TLS, caps under a flood, hostile inputs."""

from __future__ import annotations

import os
import socket
import threading
import time
from pathlib import Path

import pytest
from support import needs_symlinks

from protobench.domain.network import NetworkError, TcpSettings, TlsSettings, UdpSettings
from protobench.domain.transport import Chunk, SendRequest
from protobench.infrastructure.transports.tcp import tls as tls_module
from protobench.infrastructure.transports.tcp.backend import TcpClientBackend, TcpServerBackend
from protobench.infrastructure.transports.tcp.tls_files import MAX_PEM_BYTES
from protobench.infrastructure.transports.udp.backend import UdpBackend

FIXTURES = Path(__file__).resolve().parents[1] / "data" / "tls"
PASSWORD = "test-pass-123"


def pem(name: str) -> str:
    return str(FIXTURES / name)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def tls_server(
    port: int,
    *,
    cert: str = "server-chain.pem",
    key: str = "server.key",
    password: str | None = None,
) -> TcpServerBackend:
    tls = TlsSettings(
        enabled=True,
        ca_source="custom",
        ca_path=pem("ca.pem"),
        cert_path=pem(cert),
        key_path=pem(key),
    )
    settings = TcpSettings(
        role="server", host="127.0.0.1", port=port, connect_timeout_ms=1000, tls=tls
    )
    provider = (lambda: password) if password is not None else None
    return TcpServerBackend(settings, platform="win32", password=provider)


def tls_client(port: int, *, ca_path: str | None = None, server_name: str = "") -> TcpClientBackend:
    tls = TlsSettings(
        enabled=True,
        ca_source="custom",
        ca_path=ca_path if ca_path is not None else pem("ca.pem"),
        server_name=server_name,
    )
    settings = TcpSettings(host="127.0.0.1", port=port, connect_timeout_ms=1500, tls=tls)
    return TcpClientBackend(settings, platform="win32")


def open_client_while_pumping(server: TcpServerBackend, client: TcpClientBackend) -> None:
    errors: list[BaseException] = []

    def run() -> None:
        try:
            client.open()
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller thread
            errors.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    deadline = time.perf_counter() + 3.0
    while thread.is_alive() and time.perf_counter() < deadline:
        server.read(64, 0.05)
    thread.join(1.0)
    assert not thread.is_alive(), "client handshake did not finish in time"
    if errors:
        raise errors[0]


def test_plaintext_client_on_a_tls_port_is_rejected_without_chunks() -> None:
    port = free_port()
    server = tls_server(port)
    server.open()
    raw = socket.create_connection(("127.0.0.1", port), timeout=2.0)
    try:
        raw.sendall(b"plaintext attack\n")
        deadline = time.perf_counter() + 2.0
        received: list[Chunk] = []
        while server.handshake_failures == 0 and time.perf_counter() < deadline:
            chunk = server.read(256, 0.05)
            if chunk is not None:
                received.append(chunk)
        assert server.handshake_failures == 1
        assert server.peers() == ()
        assert received == []
        raw.settimeout(1.0)
        try:
            assert raw.recv(16) == b""
        except ConnectionResetError:
            pass
    finally:
        raw.close()
    legit = tls_client(port)
    try:
        open_client_while_pumping(server, legit)
        assert legit.write(b"ok", 1.0) == 2
        deadline = time.perf_counter() + 2.0
        chunk = None
        while chunk is None and time.perf_counter() < deadline:
            chunk = server.read(64, 0.05)
        assert chunk is not None and chunk.data == b"ok"
    finally:
        legit.close()
        server.close()


def test_tls_password_errors_never_leak_the_secret() -> None:
    wrong_secret = "S3cret!Passw0rd"
    port = free_port()
    missing = tls_server(port, key="encrypted-server.key")
    with pytest.raises(NetworkError) as found:
        missing.open()
    assert found.value.message_key == "network.error.tls_password_required"
    assert wrong_secret not in str(found.value)
    wrong = tls_server(port, key="encrypted-server.key", password=wrong_secret)
    with pytest.raises(NetworkError) as found:
        wrong.open()
    assert found.value.message_key == "network.error.tls_password_rejected"
    assert wrong_secret not in str(found.value)
    assert wrong_secret not in repr(found.value)
    good = tls_server(port, key="encrypted-server.key", password=PASSWORD)
    assert PASSWORD not in str(TlsSettings())
    good.open()
    good.close()


def test_tls_keylog_environment_is_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    keylog = tmp_path / "session-keys.log"
    monkeypatch.setenv("SSLKEYLOGFILE", str(keylog))
    context = tls_module.new_client_context(
        TlsSettings(enabled=True, ca_source="custom", ca_path=pem("ca.pem"))
    )
    assert getattr(context, "keylog_filename", None) is None
    port = free_port()
    server = tls_server(port)
    client = tls_client(port)
    server.open()
    try:
        open_client_while_pumping(server, client)
        assert client.write(b"secret-bytes", 1.0) == 12
        assert client.tls_info() is not None
    finally:
        client.close()
        server.close()
    assert not keylog.exists()


def test_hostile_pem_paths_are_refused_before_any_socket(tmp_path: Path) -> None:
    def forbidden_socket(*_args: object) -> socket.socket:
        pytest.fail("a socket was created for a refused TLS input")

    oversized = tmp_path / "huge.pem"
    with oversized.open("wb") as handle:
        handle.truncate(MAX_PEM_BYTES + 1)
    cases: list[tuple[str, str]] = [
        (str(tmp_path), "network.error.tls_file_not_regular"),
        (str(oversized), "network.error.tls_file_too_large"),
        (str(tmp_path / "absent.pem"), "network.error.tls_file_unreadable"),
    ]
    for path, key in cases:
        tls = TlsSettings(
            enabled=True, ca_source="custom", ca_path=path, cert_path=pem("server-chain.pem")
        )
        client = TcpClientBackend(
            TcpSettings(port=5000, tls=tls),
            platform="win32",
            socket_factory=forbidden_socket,
        )
        with pytest.raises(NetworkError) as found:
            client.open()
        assert found.value.message_key == key
        assert found.value.permanent
        server = TcpServerBackend(
            TcpSettings(
                role="server",
                host="127.0.0.1",
                port=5000,
                tls=TlsSettings(enabled=True, cert_path=path, key_path=pem("server.key")),
            ),
            platform="win32",
            socket_factory=forbidden_socket,
        )
        with pytest.raises(NetworkError) as found:
            server.open()
        assert found.value.message_key == key
        assert found.value.permanent


@needs_symlinks
def test_symlinked_key_is_refused_before_any_socket(tmp_path: Path) -> None:
    link = tmp_path / "key-link.pem"
    link.symlink_to(FIXTURES / "server.key")

    def forbidden_socket(*_args: object) -> socket.socket:
        pytest.fail("a socket was created for a symlinked key")

    tls = TlsSettings(enabled=True, cert_path=pem("server-chain.pem"), key_path=str(link))
    server = TcpServerBackend(
        TcpSettings(role="server", host="127.0.0.1", port=5000, tls=tls),
        platform="win32",
        socket_factory=forbidden_socket,
    )
    with pytest.raises(NetworkError) as found:
        server.open()
    assert found.value.message_key == "network.error.tls_file_symlink"


def test_tcp_server_caps_hold_under_a_client_flood() -> None:
    port = free_port()
    cap = 2048
    server = TcpServerBackend(
        TcpSettings(
            role="server",
            host="127.0.0.1",
            port=port,
            connect_timeout_ms=1000,
            max_clients=2,
            client_buffer_bytes=cap,
        ),
        platform="win32",
    )
    server.open()
    sockets = [socket.create_connection(("127.0.0.1", port), timeout=2.0) for _ in range(6)]
    try:
        deadline = time.perf_counter() + 3.0
        while time.perf_counter() < deadline and (
            len(server.peers()) != 2 or server.rejected_clients != 4
        ):
            server.read(256, 0.05)
        assert len(server.peers()) == 2
        assert server.rejected_clients == 4
        for sock in sockets[:2]:
            sock.sendall(b"F" * (256 * 1024))
        received = 0
        deadline = time.perf_counter() + 3.0
        while time.perf_counter() < deadline and received < 64 * 1024:
            chunk = server.read(512, 0.05)
            if chunk is not None:
                received += len(chunk.data)
                assert len(chunk.data) <= max(512, cap)
            for client in server._clients.values():  # pyright: ignore[reportPrivateUsage]
                assert len(client.pending) <= cap
        assert received > 0
        target = server.peers()[0]
        server.set_target(target)
        assert server.write(b"still alive", 1.0) == 11
    finally:
        for sock in sockets:
            sock.close()
        server.close()


def test_oversized_udp_datagram_is_refused_without_delivery() -> None:
    port_a = free_udp_port()
    port_b = free_udp_port()
    sender = UdpBackend(
        UdpSettings(
            bind_host="127.0.0.1",
            bind_port=port_a,
            remote_host="127.0.0.1",
            remote_port=port_b,
            max_datagram=16,
        ),
        platform="win32",
    )
    receiver = UdpBackend(
        UdpSettings(
            bind_host="127.0.0.1",
            bind_port=port_b,
            remote_host="127.0.0.1",
            remote_port=port_a,
        ),
        platform="win32",
    )
    sender.open()
    receiver.open()
    try:
        assert sender.write(b"x" * 16, 1.0) == 16
        assert receiver.read(64, 1.0) == Chunk(b"x" * 16, True, "127.0.0.1:" + str(port_a))
        with pytest.raises(NetworkError) as found:
            sender.write(b"x" * 17, 1.0)
        assert found.value.message_key == "network.error.datagram_too_large"
        assert receiver.read(64, 0.1) is None
    finally:
        sender.close()
        receiver.close()


def test_targets_and_peers_reject_control_characters_and_oversize() -> None:
    for bad in ("peer\ninject", "x" * 129, "peer\x00"):
        with pytest.raises(ValueError):
            SendRequest(1, b"x", target=bad)
        with pytest.raises(ValueError):
            Chunk(b"x", True, bad)


def test_process_environment_has_no_tls_keylog_side_effect() -> None:
    # The stdlib helper reads SSLKEYLOGFILE; our contexts must never call it implicitly.
    if "SSLKEYLOGFILE" in os.environ:
        pytest.skip("SSLKEYLOGFILE is set in this environment")
    context = tls_module.new_client_context(TlsSettings())
    assert getattr(context, "keylog_filename", None) is None


def test_tls_file_preflight_is_local_role_aware_and_redacts_credentials(tmp_path: Path) -> None:
    absent = str(tmp_path / "private-key.pem")
    secret = "wrong-password"
    encrypted = TlsSettings(
        enabled=True, cert_path=pem("server-chain.pem"), key_path=pem("encrypted-server.key")
    )
    missing = TlsSettings(enabled=True, cert_path=pem("server-chain.pem"), key_path=absent)
    assert tls_module.check_tls_files(missing, "client", secret) is None
    assert tls_module.check_tls_files(missing, "server", secret) == (
        "key",
        "network.error.tls_file_unreadable",
    )
    assert tls_module.check_tls_files(encrypted, "server", secret) == (
        "password",
        "network.error.tls_password_rejected",
    )
    assert tls_module.check_tls_files(encrypted, "server", None) == (
        "password",
        "network.error.tls_password_required",
    )
    assert tls_module.check_tls_files(encrypted, "server", PASSWORD) is None
    ignored = TlsSettings(enabled=True, verify="encrypt_only", ca_source="custom", ca_path=absent)
    assert tls_module.check_tls_files(ignored, "client", None) is None
