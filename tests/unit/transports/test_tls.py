"""TLS over the TCP backends: verification, identity, versions, passwords and mTLS modes."""

from __future__ import annotations

import socket
import ssl
import threading
import time
from pathlib import Path

import pytest

from protobench.domain.network import NetworkError, TcpSettings, TlsSettings
from protobench.domain.transport import Chunk
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.infrastructure.transports.tcp import tls as tls_module
from protobench.infrastructure.transports.tcp.backend import (
    TcpClientBackend,
    TcpServerBackend,
)

from support import private_attribute

FIXTURES = Path(__file__).resolve().parents[2] / "data" / "tls"
PASSWORD = "test-pass-123"


def pem(name: str) -> str:
    return str(FIXTURES / name)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def tls_server(
    port: int,
    *,
    host: str = "127.0.0.1",
    cert: str = "server-chain.pem",
    key: str | None = "server.key",
    ca_source: str = "custom",
    client_auth: str = "none",
    client_buffer_bytes: int = 1024 * 1024,
    password: str | None = None,
) -> TcpServerBackend:
    tls = TlsSettings(
        enabled=True,
        ca_source=ca_source,
        ca_path=pem("ca.pem") if ca_source == "custom" else "",
        cert_path=pem(cert),
        key_path=pem(key) if key else "",
        client_auth=client_auth,
    )
    settings = TcpSettings(
        role="server",
        host=host,
        port=port,
        connect_timeout_ms=1000,
        tls=tls,
        client_buffer_bytes=client_buffer_bytes,
    )
    provider = (lambda: password) if password is not None else None
    return TcpServerBackend(settings, platform="win32", password=provider)


def tls_client(
    port: int,
    *,
    host: str = "127.0.0.1",
    ca_source: str = "custom",
    verify: str = "verify",
    server_name: str = "",
    client_cert: str | None = None,
    client_key: str | None = None,
    password: str | None = None,
) -> TcpClientBackend:
    tls = TlsSettings(
        enabled=True,
        verify=verify,
        ca_source=ca_source,
        ca_path=pem("ca.pem") if ca_source == "custom" else "",
        server_name=server_name,
        cert_path=pem(client_cert) if client_cert else "",
        key_path=pem(client_key) if client_key else "",
        present_client_cert=client_cert is not None,
    )
    settings = TcpSettings(host=host, port=port, connect_timeout_ms=1500, tls=tls)
    provider = (lambda: password) if password is not None else None
    return TcpClientBackend(settings, platform="win32", password=provider)


def open_client_while_pumping(server: TcpServerBackend, client: TcpClientBackend) -> None:
    """A TLS client handshake needs the server to accept; pump its read loop meanwhile."""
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


def exchange(server: TcpServerBackend, client: TcpClientBackend) -> None:
    assert client.write(b"ping", 1.0) == 4
    deadline = time.perf_counter() + 2.0
    chunk = None
    while chunk is None and time.perf_counter() < deadline:
        chunk = server.read(64, 0.05)
    assert chunk is not None and chunk.data == b"ping"
    assert server.write(b"pong", 1.0) == 4
    assert client.read(64, 1.0) == Chunk(b"pong")


def test_tls_exchange_verifies_chain_and_ip_san() -> None:
    port = free_port()
    server = tls_server(port)
    client = tls_client(port)
    server.open()
    try:
        open_client_while_pumping(server, client)
        exchange(server, client)
        client_info = client.tls_info()
        server_info = server.tls_info()
        assert client_info is not None and server_info is not None
        assert client_info.version in ("TLSv1.2", "TLSv1.3")
        assert client_info.version == server_info.version
        assert client_info.cipher and server_info.cipher
    finally:
        client.close()
        server.close()


def test_tls_dns_san_is_verified_for_localhost() -> None:
    port = free_port()
    server = tls_server(port, host="localhost")
    client = tls_client(port, host="localhost")
    server.open()
    try:
        open_client_while_pumping(server, client)
        exchange(server, client)
    finally:
        client.close()
        server.close()


def test_tls_rejects_a_certificate_from_another_ca() -> None:
    port = free_port()
    server = tls_server(port, cert="other-server-chain.pem")
    client = tls_client(port)
    server.open()
    try:
        with pytest.raises(NetworkError) as found:
            open_client_while_pumping(server, client)
        assert found.value.message_key == "network.error.tls_verify_failed"
        assert found.value.permanent
        assert server.peers() == ()
    finally:
        client.close()
        server.close()


def test_tls_rejects_a_wrong_host_name_and_honours_the_override() -> None:
    port = free_port()
    server = tls_server(port, cert="wrong-host-chain.pem")
    server.open()
    failing = tls_client(port)
    override = tls_client(port, server_name="wrong.example")
    try:
        with pytest.raises(NetworkError) as found:
            open_client_while_pumping(server, failing)
        assert found.value.message_key == "network.error.tls_verify_failed"
        failing.close()
        open_client_while_pumping(server, override)
        exchange(server, override)
    finally:
        failing.close()
        override.close()
        server.close()


def test_tls_rejects_an_expired_certificate() -> None:
    port = free_port()
    server = tls_server(port, cert="expired-chain.pem")
    client = tls_client(port)
    server.open()
    try:
        with pytest.raises(NetworkError) as found:
            open_client_while_pumping(server, client)
        assert found.value.message_key == "network.error.tls_verify_failed"
    finally:
        client.close()
        server.close()


def test_encrypt_only_mode_skips_verification_but_still_encrypts() -> None:
    port = free_port()
    server = tls_server(port, cert="wrong-host-chain.pem")
    client = tls_client(port, verify="encrypt_only", ca_source="system")
    server.open()
    try:
        open_client_while_pumping(server, client)
        exchange(server, client)
        info = client.tls_info()
        assert info is not None and info.version in ("TLSv1.2", "TLSv1.3")
    finally:
        client.close()
        server.close()


def test_tls_contexts_keep_the_minimum_version_and_never_write_a_keylog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keylog = tmp_path / "keys.log"
    monkeypatch.setenv("SSLKEYLOGFILE", str(keylog))
    client_ctx = tls_module.new_client_context(
        TlsSettings(enabled=True, ca_source="custom", ca_path=pem("ca.pem"))
    )
    server_ctx = tls_module.new_server_context(
        TlsSettings(enabled=True, cert_path=pem("server-chain.pem"), key_path=pem("server.key"))
    )
    for context in (client_ctx, server_ctx):
        assert context.minimum_version == ssl.TLSVersion.TLSv1_2
        assert getattr(context, "keylog_filename", None) is None
    assert client_ctx.verify_mode == ssl.CERT_REQUIRED
    assert client_ctx.check_hostname is True
    assert client_ctx.hostname_checks_common_name is False
    assert server_ctx.verify_mode == ssl.CERT_NONE

    port = free_port()
    server = tls_server(port)
    client = tls_client(port)
    server.open()
    try:
        open_client_while_pumping(server, client)
        exchange(server, client)
    finally:
        client.close()
        server.close()
    assert not keylog.exists()


def test_encrypted_key_needs_the_password_and_never_leaks_it() -> None:
    port = free_port()
    server = tls_server(port, key="encrypted-server.key")
    with pytest.raises(NetworkError) as found:
        server.open()
    assert found.value.message_key == "network.error.tls_password_required"
    assert found.value.permanent
    assert PASSWORD not in str(found.value)

    wrong = tls_server(port, key="encrypted-server.key", password="not-the-password")
    with pytest.raises(NetworkError) as found:
        wrong.open()
    assert found.value.message_key == "network.error.tls_password_rejected"
    assert "not-the-password" not in str(found.value)

    right = tls_server(port, key="encrypted-server.key", password=PASSWORD)
    client = tls_client(port)
    right.open()
    try:
        open_client_while_pumping(right, client)
        exchange(right, client)
    finally:
        client.close()
        right.close()


def test_combined_pem_with_key_before_chain_is_accepted() -> None:
    port = free_port()
    server = tls_server(port, cert="server-combined.pem", key=None)
    client = tls_client(port)
    server.open()
    try:
        open_client_while_pumping(server, client)
        exchange(server, client)
    finally:
        client.close()
        server.close()


def test_client_certificate_is_required_when_the_server_asks() -> None:
    port = free_port()
    server = tls_server(port, client_auth="require")
    without = tls_client(port)
    with_cert = tls_client(port, client_cert="client-chain.pem", client_key="client.key")
    server.open()
    try:
        try:
            open_client_while_pumping(server, without)
        except NetworkError as exc:
            assert exc.message_key in {
                "network.error.tls_handshake_failed",
                "network.error.tls_verify_failed",
            }
        # TLS 1.3 lets the client finish before the server rejects the missing certificate.
        deadline = time.perf_counter() + 2.0
        while server.handshake_failures == 0 and time.perf_counter() < deadline:
            server.read(64, 0.05)
        assert server.handshake_failures == 1
        assert server.peers() == ()
        without.close()
        open_client_while_pumping(server, with_cert)
        exchange(server, with_cert)
    finally:
        without.close()
        with_cert.close()
        server.close()


def test_tls_1_2_peer_is_accepted_and_reported() -> None:
    server_tls = TlsSettings(
        enabled=True, cert_path=pem("server-chain.pem"), key_path=pem("server.key")
    )
    client_tls = TlsSettings(enabled=True, ca_source="custom", ca_path=pem("ca.pem"))
    server_context = tls_module.new_server_context(server_tls)
    server_context.maximum_version = ssl.TLSVersion.TLSv1_2
    client_context = tls_module.new_client_context(client_tls)
    left, right = socket.socketpair()
    clock = PerfCounterClock()
    deadline = clock.monotonic_ns() + 5_000_000_000
    errors: list[BaseException] = []

    def serve() -> None:
        try:
            tls_module.server_handshake(right, server_context, deadline, clock, lambda: False)
        except BaseException as exc:  # noqa: BLE001 - asserted in the main thread
            errors.append(exc)

    thread = threading.Thread(target=serve)
    thread.start()
    try:
        wrapped = tls_module.client_handshake(
            left, client_context, "localhost", client_tls, deadline, clock, lambda: False
        )
        thread.join(2.0)
        assert not errors
        info = tls_module.negotiated(wrapped)
        assert info is not None and info.version == "TLSv1.2"
        wrapped.close()
    finally:
        right.close()


def test_server_auth_certificate_is_not_a_client_certificate() -> None:
    port = free_port()
    server = tls_server(port, client_auth="require")
    wrong = tls_client(port, client_cert="server-chain.pem", client_key="server.key")
    server.open()
    try:
        try:
            open_client_while_pumping(server, wrong)
        except NetworkError:
            pass
        deadline = time.perf_counter() + 2.0
        while server.handshake_failures == 0 and time.perf_counter() < deadline:
            server.read(64, 0.05)
        assert server.handshake_failures == 1
        assert server.peers() == ()
    finally:
        wrong.close()
        server.close()


def test_client_certificate_is_optional_when_the_server_requests_it() -> None:
    port = free_port()
    server = tls_server(port, client_auth="request")
    without = tls_client(port)
    with_cert = tls_client(port, client_cert="client-chain.pem", client_key="client.key")
    server.open()
    try:
        open_client_while_pumping(server, without)
        exchange(server, without)
        without.close()
        open_client_while_pumping(server, with_cert)
        exchange(server, with_cert)
    finally:
        without.close()
        with_cert.close()
        server.close()


def test_client_cancel_interrupts_a_stalled_tls_handshake() -> None:
    port = free_port()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", port))
    listener.listen(1)
    listener.settimeout(2.0)
    tls = TlsSettings(enabled=True, ca_source="system")
    client = TcpClientBackend(
        TcpSettings(host="127.0.0.1", port=port, connect_timeout_ms=5000, tls=tls),
        platform="win32",
    )
    errors: list[BaseException] = []

    def run() -> None:
        try:
            client.open()
        except BaseException as exc:  # noqa: BLE001 - asserted in the main thread
            errors.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    conn, _address = listener.accept()
    try:
        time.sleep(0.05)
        started = time.perf_counter()
        client.cancel()
        thread.join(2.0)
        assert not thread.is_alive()
        assert time.perf_counter() - started < 1.0
        assert len(errors) == 1
        assert isinstance(errors[0], NetworkError)
        assert errors[0].message_key == "network.error.cancelled"
    finally:
        conn.close()
        listener.close()
        client.close()


def test_slow_handshake_does_not_block_an_established_client() -> None:
    port = free_port()
    server = tls_server(port)
    good = tls_client(port)
    server.open()
    slow = socket.create_connection(("127.0.0.1", port), timeout=2.0)
    try:
        open_client_while_pumping(server, good)
        deadline = time.perf_counter() + 2.0
        while not private_attribute(server, "_handshaking") and time.perf_counter() < deadline:
            server.read(64, 0.02)
        assert private_attribute(server, "_handshaking")
        assert good.write(b"fast", 1.0) == 4
        started = time.perf_counter()
        chunk = None
        while chunk is None and time.perf_counter() - started < 0.4:
            chunk = server.read(64, 0.02)
        assert chunk is not None and chunk.data == b"fast"
        assert time.perf_counter() - started < 0.4
        assert server.handshake_failures == 0
        deadline = time.perf_counter() + 2.5
        while server.handshake_failures == 0 and time.perf_counter() < deadline:
            server.read(64, 0.05)
        assert server.handshake_failures == 1
        assert len(server.peers()) == 1
        exchange(server, good)
    finally:
        slow.close()
        good.close()
        server.close()


def test_tls_settings_errors_block_open_before_any_socket() -> None:
    client = TcpClientBackend(
        TcpSettings(
            port=5000,
            tls=TlsSettings(enabled=True, ca_source="custom", ca_path=""),
        ),
        platform="win32",
    )
    with pytest.raises(NetworkError) as found:
        client.open()
    assert found.value.message_key == "network.error.tls_ca_path_required"
    assert found.value.permanent
    server = TcpServerBackend(
        TcpSettings(role="server", host="127.0.0.1", port=5000, tls=TlsSettings(enabled=True)),
        platform="win32",
    )
    with pytest.raises(NetworkError) as found:
        server.open()
    assert found.value.message_key == "network.error.tls_cert_required"
    assert found.value.permanent


def test_tls_file_errors_are_permanent_and_translated(tmp_path: Path) -> None:
    with pytest.raises(NetworkError) as found:
        TcpServerBackend(
            TcpSettings(
                role="server",
                host="127.0.0.1",
                port=5000,
                tls=TlsSettings(
                    enabled=True, cert_path=str(tmp_path / "absent.pem"), key_path=pem("server.key")
                ),
            ),
            platform="win32",
        ).open()
    assert found.value.message_key == "network.error.tls_file_unreadable"
    assert found.value.permanent

    garbage = tmp_path / "garbage.pem"
    garbage.write_bytes(b"not a certificate at all")
    with pytest.raises(NetworkError) as found:
        TcpClientBackend(
            TcpSettings(
                port=5000,
                tls=TlsSettings(enabled=True, ca_source="custom", ca_path=str(garbage)),
            ),
            platform="win32",
        ).open()
    assert found.value.message_key == "network.error.tls_ca_rejected"
    assert found.value.permanent

    bad_cert = tmp_path / "bad-cert.pem"
    bad_cert.write_bytes(b"not a certificate at all")
    with pytest.raises(NetworkError) as found:
        TcpServerBackend(
            TcpSettings(
                role="server",
                host="127.0.0.1",
                port=5000,
                tls=TlsSettings(enabled=True, cert_path=str(bad_cert), key_path=pem("server.key")),
            ),
            platform="win32",
        ).open()
    assert found.value.message_key == "network.error.tls_cert_rejected"
    assert found.value.permanent


def test_system_trust_does_not_accept_the_test_ca() -> None:
    port = free_port()
    server = tls_server(port)
    client = tls_client(port, ca_source="system")
    server.open()
    try:
        with pytest.raises(NetworkError) as found:
            open_client_while_pumping(server, client)
        assert found.value.message_key == "network.error.tls_verify_failed"
    finally:
        client.close()
        server.close()


def test_server_drains_one_tls_record_in_capped_reads_without_more_input() -> None:
    port = free_port()
    server = tls_server(port, client_buffer_bytes=1024)
    first, second = tls_client(port), tls_client(port)
    server.open()
    try:
        open_client_while_pumping(server, first)
        open_client_while_pumping(server, second)
        payload = bytes(range(256)) * 16
        assert first.write(payload, 1.0) == len(payload)
        pieces = [server.read(len(payload), 0.5) for _ in range(4)]
        assert all(chunk and len(chunk.data) == 1024 for chunk in pieces)
        assert b"".join(chunk.data for chunk in pieces if chunk) == payload
        exchange(server, second)
    finally:
        first.close()
        second.close()
        server.close()


def test_server_handshake_failures_are_reported_safely_without_losing_clients() -> None:
    from protobench.application.transport.delivery import SessionDelivery
    from protobench.domain.transport import ChannelError, ChannelState, Frame, StateChanged
    from protobench.infrastructure.transports.worker import ChannelWorker

    port = free_port()
    server = tls_server(port, client_auth="require")
    good = tls_client(port, client_cert="client-chain.pem", client_key="client.key")
    delivery = SessionDelivery(lambda _lane: None)
    worker = ChannelWorker(lambda: server, delivery, PerfCounterClock(), read_quantum_s=0.005)
    worker.start()
    try:
        deadline = time.perf_counter() + 2
        while StateChanged(ChannelState.OPEN) not in delivery.drain_control():
            assert time.perf_counter() < deadline
            time.sleep(0.001)
        good.open()
        for _ in range(3):
            bad = tls_client(port)
            try:
                bad.open()
            except NetworkError as exc:
                assert exc.message_key == "network.error.tls_handshake_failed"
            finally:
                bad.close()
        good.write(b"alive", 1)
        deadline = time.perf_counter() + 2
        events: list[object] = []
        while time.perf_counter() < deadline:
            events.extend(delivery.drain_control())
            if server.handshake_failures == 3 and any(isinstance(e, Frame) for e in events):
                break
            time.sleep(0.001)
        assert server.handshake_failures == 3
        assert [e.data for e in events if isinstance(e, Frame)] == [b"alive"]
        assert [e for e in events if isinstance(e, ChannelError)] == [
            ChannelError("network.error.tls_handshake_failed")
        ]
    finally:
        good.close()
        worker.close()
        assert worker.join(1)
