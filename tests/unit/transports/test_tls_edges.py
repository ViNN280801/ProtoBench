"""TLS error and handshake branches with fake sockets and monkeypatched helpers."""

from __future__ import annotations

import select
import ssl
from pathlib import Path
from typing import Any

import pytest
from support import private_attribute

from protobench.domain.network import NetworkError, TlsSettings
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.infrastructure.transports.tcp import tls as tls_module

FIXTURES = Path(__file__).resolve().parents[2] / "data" / "tls"


def pem(name: str) -> str:
    return str(FIXTURES / name)


class FakeWrapped:
    def __init__(self, effects: list[BaseException | None] | None = None) -> None:
        self.effects: list[BaseException | None] = list(effects or [])
        self.timeouts: list[float | None] = []
        self.closed = 0

    def settimeout(self, value: float | None) -> None:
        self.timeouts.append(value)

    def do_handshake(self) -> None:
        if self.effects:
            effect = self.effects.pop(0)
            if effect is not None:
                raise effect

    def version(self) -> str | None:
        return "TLSv1.3"

    def cipher(self) -> tuple[str, str, int] | None:
        return ("TLS_AES_256_GCM_SHA384", "TLSv1.3", 256)

    def close(self) -> None:
        self.closed += 1


def test_system_trust_failure_is_translated(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise ssl.SSLError("no store")

    monkeypatch.setattr(ssl.SSLContext, "load_default_certs", fail)
    with pytest.raises(NetworkError) as found:
        tls_module.new_client_context(TlsSettings(enabled=True, ca_source="system"))
    assert found.value.message_key == "network.error.tls_ca_rejected"
    assert found.value.permanent


def test_certificate_and_key_mismatch_is_a_certificate_error() -> None:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with pytest.raises(NetworkError) as found:
        tls_module._load_certificate(  # pyright: ignore[reportPrivateUsage]
            context, pem("server-chain.pem"), pem("client.key"), None
        )
    assert found.value.message_key == "network.error.tls_cert_rejected"


def test_legacy_encrypted_marker_asks_for_a_password(tmp_path: Path) -> None:
    key = tmp_path / "legacy.key"
    key.write_text(
        "-----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,00\n",
        encoding="ascii",
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with pytest.raises(NetworkError) as found:
        tls_module._load_certificate(  # pyright: ignore[reportPrivateUsage]
            context, pem("server-chain.pem"), str(key), None
        )
    assert found.value.message_key == "network.error.tls_password_required"


def test_handshake_branches_are_classified(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = PerfCounterClock()
    deadline = clock.monotonic_ns() + 5_000_000_000
    handshake: Any = private_attribute(tls_module, "_handshake")

    with pytest.raises(NetworkError) as found:
        handshake(FakeWrapped(), deadline, clock, lambda: True)
    assert found.value.message_key == "network.error.cancelled"

    with pytest.raises(NetworkError) as found:
        handshake(FakeWrapped(), 0, clock, lambda: False)
    assert found.value.message_key == "network.error.tls_handshake_timeout"

    handshake(FakeWrapped([TimeoutError("slow")]), deadline, clock, lambda: False)

    monkeypatch.setattr(select, "select", lambda *_a: ([FakeWrapped()], [], []))
    handshake(FakeWrapped([ssl.SSLWantReadError("wait")]), deadline, clock, lambda: False)

    monkeypatch.setattr(select, "select", lambda *_a: ([], [FakeWrapped()], []))
    handshake(FakeWrapped([ssl.SSLWantWriteError("wait")]), deadline, clock, lambda: False)

    for error, key, permanent in (
        (ssl.SSLCertVerificationError("bad"), "network.error.tls_verify_failed", True),
        (ssl.SSLError("bad"), "network.error.tls_handshake_failed", True),
        (OSError("net"), "network.error.tls_handshake_failed", False),
    ):
        with pytest.raises(NetworkError) as found:
            handshake(FakeWrapped([error]), deadline, clock, lambda: False)
        assert found.value.message_key == key
        assert found.value.permanent is permanent


def test_wait_loops_end_on_cancel_and_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = PerfCounterClock()
    deadline = clock.monotonic_ns() + 20_000_000
    wait: Any = private_attribute(tls_module, "_wait")
    wrapped = FakeWrapped()
    flags = [False]
    monkeypatch.setattr(select, "select", lambda *_a: ([], [], []))

    def flip() -> bool:
        flags[0] = not flags[0]
        return flags[0]

    with pytest.raises(NetworkError) as found:
        wait(wrapped, True, deadline, clock, flip)
    assert found.value.message_key == "network.error.cancelled"

    with pytest.raises(NetworkError) as found:
        wait(wrapped, False, deadline, clock, lambda: False)
    assert found.value.message_key == "network.error.tls_handshake_timeout"


def test_negotiated_and_quiet_close() -> None:
    wrapped = FakeWrapped()
    info = tls_module.negotiated(wrapped)  # type: ignore[arg-type]
    assert info is not None and info.version == "TLSv1.3"

    class NoCipher(FakeWrapped):
        def cipher(self) -> tuple[str, str, int] | None:
            return None

    class NoVersion(FakeWrapped):
        def version(self) -> str | None:
            return None

    assert tls_module.negotiated(NoCipher()) is None  # type: ignore[arg-type]
    assert tls_module.negotiated(NoVersion()) is None  # type: ignore[arg-type]
    tls_module.close_tls_quietly(None)

    class Angry(FakeWrapped):
        def close(self) -> None:
            raise OSError("gone")

    tls_module.close_tls_quietly(Angry())  # type: ignore[arg-type]


def test_handshake_wrappers_report_wrap_failures() -> None:
    class BadContext:
        def __init__(self, error: BaseException) -> None:
            self.error = error

        def wrap_socket(self, *_args: object, **_kwargs: object) -> Any:
            raise self.error

    for error in (ssl.SSLError("bad"), ValueError("bad"), OSError("bad")):
        context: Any = BadContext(error)
        with pytest.raises(NetworkError) as found:
            tls_module.client_handshake(
                object(),  # type: ignore[arg-type]
                context,
                "localhost",
                TlsSettings(enabled=True),
                0,
                PerfCounterClock(),
                lambda: False,
            )
        assert found.value.message_key == "network.error.tls_handshake_failed"
        assert found.value.permanent
        with pytest.raises(NetworkError) as found:
            tls_module.server_handshake(
                object(),  # type: ignore[arg-type]
                context,
                0,
                PerfCounterClock(),
                lambda: False,
            )
        assert found.value.message_key == "network.error.tls_handshake_failed"
