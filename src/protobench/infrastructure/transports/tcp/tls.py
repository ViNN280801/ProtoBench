"""TLS contexts and handshakes over the standard library ssl module (W6 answers 1-9).

Fail-closed by construction: TLS 1.2 is the minimum, chain and host name are verified by
default with SAN only (no CN fallback, reverse DNS is never used), no plain TCP fallback
exists, and session-key export is switched off explicitly (CPython's ``create_default_context``
would read ``SSLKEYLOGFILE``; this module builds the context directly and never sets a
keylog file).
"""

from __future__ import annotations

import select
import socket
import ssl
from collections.abc import Callable

from protobench.application.transport.ports import Clock
from protobench.domain.network import NetworkError, TlsNegotiated, TlsSettings, tls_identity
from protobench.infrastructure.transports.network_options import SELECT_SLICE_S, close_quietly
from protobench.infrastructure.transports.tcp.tls_files import (
    private_snapshot,
    read_pem_bytes,
)

MINIMUM_VERSION = ssl.TLSVersion.TLSv1_2
_ENCRYPTED_MARKERS = (b"ENCRYPTED PRIVATE KEY", b"Proc-Type: 4,ENCRYPTED")


def _disallow_keylog(context: ssl.SSLContext) -> None:
    """Never export session secrets: clear any keylog file, whatever the host set."""
    setattr(context, "keylog_filename", None)  # noqa: B010 - typeshed types it as str only


def new_client_context(tls: TlsSettings, *, password: str | None = None) -> ssl.SSLContext:
    """Build the client context; system or custom CA replacement, SAN-only identity."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    _disallow_keylog(context)
    context.minimum_version = MINIMUM_VERSION
    context.hostname_checks_common_name = False
    if tls.verify == "encrypt_only":
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    else:
        context.verify_mode = ssl.CERT_REQUIRED
        context.check_hostname = True
        _load_trust(context, tls, ssl.Purpose.SERVER_AUTH)
    if tls.present_client_cert:
        _load_certificate(context, tls.cert_path, tls.key_path, password)
    return context


def new_server_context(tls: TlsSettings, *, password: str | None = None) -> ssl.SSLContext:
    """Build the server context: its own certificate and the chosen client-certificate mode."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    _disallow_keylog(context)
    context.minimum_version = MINIMUM_VERSION
    _load_certificate(context, tls.cert_path, tls.key_path, password)
    if tls.client_auth == "none":
        context.verify_mode = ssl.CERT_NONE
        return context
    context.verify_mode = ssl.CERT_OPTIONAL if tls.client_auth == "request" else ssl.CERT_REQUIRED
    _load_trust(context, tls, ssl.Purpose.CLIENT_AUTH)
    return context


def _load_trust(context: ssl.SSLContext, tls: TlsSettings, purpose: ssl.Purpose) -> None:
    if tls.ca_source == "system":
        try:
            context.load_default_certs(purpose)
        except (ssl.SSLError, OSError) as exc:
            raise NetworkError("network.error.tls_ca_rejected", permanent=True) from exc
        return
    data = read_pem_bytes(tls.ca_path)
    with private_snapshot({"ca.pem": data}) as directory:
        try:
            context.load_verify_locations(cafile=str(directory / "ca.pem"))
        except (ssl.SSLError, ValueError, OSError) as exc:
            raise NetworkError("network.error.tls_ca_rejected", permanent=True) from exc


class _KeyFileError(NetworkError):
    """An error reading a separate key rather than the certificate file."""


def check_tls_files(tls: TlsSettings, role: str, password: str | None) -> tuple[str, str] | None:
    """Check active local files using the same bounded loaders as the transport."""
    if not tls.enabled:
        return None
    server = role == "server"
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
    _disallow_keylog(context)
    verify = tls.client_auth != "none" if server else tls.verify == "verify"
    if verify and tls.ca_source == "custom":
        try:
            purpose = ssl.Purpose.CLIENT_AUTH if server else ssl.Purpose.SERVER_AUTH
            _load_trust(context, tls, purpose)
        except NetworkError as exc:
            return "ca", exc.message_key
    if server or tls.present_client_cert:
        try:
            _load_certificate(context, tls.cert_path, tls.key_path, password)
        except _KeyFileError as exc:
            return "key", exc.message_key
        except NetworkError as exc:
            if exc.message_key in (
                "network.error.tls_password_rejected",
                "network.error.tls_password_required",
            ):
                return "password", exc.message_key
            return "cert", exc.message_key
    return None


def _load_certificate(
    context: ssl.SSLContext, cert_path: str, key_path: str, password: str | None
) -> None:
    certificate = read_pem_bytes(cert_path)
    try:
        key = read_pem_bytes(key_path) if key_path else None
    except NetworkError as exc:
        raise _KeyFileError(exc.message_key, permanent=True) from exc
    combined = key if key is not None else certificate
    encrypted = _is_encrypted(combined)
    if password is None and encrypted:
        raise NetworkError("network.error.tls_password_required", permanent=True)
    files: dict[str, bytes] = {"cert.pem": certificate}
    if key is not None:
        files["key.pem"] = key
    with private_snapshot(files) as directory:
        cert_file = str(directory / "cert.pem")
        key_file = str(directory / "key.pem") if key is not None else None
        try:
            # Never let OpenSSL ask for input if a PEM marker went unrecognized.
            context.load_cert_chain(cert_file, key_file, password=password or "")
        except ssl.SSLError as exc:
            key_name = _certificate_error_key(
                exc, encrypted=encrypted, has_password=password is not None
            )
            raise NetworkError(key_name, permanent=True) from exc
        except (OSError, ValueError) as exc:
            raise NetworkError("network.error.tls_cert_rejected", permanent=True) from exc


def _is_encrypted(pem: bytes) -> bool:
    return any(marker in pem for marker in _ENCRYPTED_MARKERS)


def _certificate_error_key(exc: ssl.SSLError, *, encrypted: bool, has_password: bool) -> str:
    """OpenSSL reports a bad password as a bare PEM error; the encrypted marker decides."""
    text = str(exc).lower()
    if "mismatch" in text:
        return "network.error.tls_cert_rejected"
    if encrypted and has_password:
        return "network.error.tls_password_rejected"
    return "network.error.tls_cert_rejected"


def client_handshake(
    sock: socket.socket,
    context: ssl.SSLContext,
    host: str,
    tls: TlsSettings,
    deadline_ns: int,
    clock: Clock,
    cancelled: Callable[[], bool],
) -> ssl.SSLSocket:
    """Wrap and handshake a client connection within the deadline, fail-closed."""
    identity = tls_identity(tls, host)
    try:
        wrapped = context.wrap_socket(sock, server_hostname=identity, do_handshake_on_connect=False)
    except (ssl.SSLError, ValueError, OSError) as exc:
        raise NetworkError("network.error.tls_handshake_failed", permanent=True) from exc
    _handshake(wrapped, deadline_ns, clock, cancelled)
    return wrapped


def server_handshake(
    sock: socket.socket,
    context: ssl.SSLContext,
    deadline_ns: int,
    clock: Clock,
    cancelled: Callable[[], bool],
) -> ssl.SSLSocket:
    """Wrap and handshake one accepted server connection within the deadline."""
    try:
        wrapped = context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False)
    except (ssl.SSLError, ValueError, OSError) as exc:
        raise NetworkError("network.error.tls_handshake_failed", permanent=True) from exc
    _handshake(wrapped, deadline_ns, clock, cancelled)
    return wrapped


def _handshake(
    wrapped: ssl.SSLSocket,
    deadline_ns: int,
    clock: Clock,
    cancelled: Callable[[], bool],
) -> None:
    while True:
        if cancelled():
            raise NetworkError("network.error.cancelled")
        remaining_ns = deadline_ns - clock.monotonic_ns()
        if remaining_ns <= 0:
            raise NetworkError("network.error.tls_handshake_timeout")
        wrapped.settimeout(min(SELECT_SLICE_S, max(0.001, remaining_ns / 1_000_000_000)))
        try:
            wrapped.do_handshake()
            return
        except ssl.SSLWantReadError:
            _wait(wrapped, True, deadline_ns, clock, cancelled)
        except ssl.SSLWantWriteError:
            _wait(wrapped, False, deadline_ns, clock, cancelled)
        except TimeoutError:
            continue
        except (ssl.SSLError, OSError) as exc:
            raise _handshake_error(exc, cancelled()) from exc


def _handshake_error(exc: ssl.SSLError | OSError, was_cancelled: bool) -> NetworkError:
    if was_cancelled:
        return NetworkError("network.error.cancelled")
    if isinstance(exc, ssl.SSLCertVerificationError):
        return NetworkError("network.error.tls_verify_failed", permanent=True)
    if isinstance(exc, ssl.SSLError):
        return NetworkError("network.error.tls_handshake_failed", permanent=True)
    return NetworkError("network.error.tls_handshake_failed")


def _wait(
    wrapped: ssl.SSLSocket,
    for_read: bool,
    deadline_ns: int,
    clock: Clock,
    cancelled: Callable[[], bool],
) -> None:
    while True:
        if cancelled():
            raise NetworkError("network.error.cancelled")
        remaining_ns = deadline_ns - clock.monotonic_ns()
        if remaining_ns <= 0:
            raise NetworkError("network.error.tls_handshake_timeout")
        wait_s = min(SELECT_SLICE_S, remaining_ns / 1_000_000_000)
        reads = [wrapped] if for_read else []
        writes = [] if for_read else [wrapped]
        readable, writable, _exceptional = select.select(reads, writes, [], wait_s)
        if readable or writable:
            return


def negotiated(wrapped: ssl.SSLSocket) -> TlsNegotiated | None:
    """The version and cipher of a finished handshake, or ``None`` when unavailable."""
    version = wrapped.version()
    cipher = wrapped.cipher()
    if not version or cipher is None:
        return None
    return TlsNegotiated(version=version, cipher=cipher[0])


def close_tls_quietly(wrapped: ssl.SSLSocket | None) -> None:
    """Close a TLS wrapper without an unwrap round trip that could block."""
    close_quietly(wrapped)
