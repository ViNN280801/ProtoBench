"""Validation branches of the transport and network value objects."""

from __future__ import annotations

import math
from typing import Any, cast

import pytest

from protobench.domain.network import (
    NetworkError,
    TlsNegotiated,
    check_host,
    check_multicast_interface,
    check_path,
    check_peer_text,
)
from protobench.domain.transport import (
    Chunk,
    ControlOp,
    PeersChanged,
    RecordedValue,
    SendRequest,
    TlsNegotiatedChanged,
    TxStatus,
)


def test_status_terminal_flags() -> None:
    assert not TxStatus.QUEUED.terminal
    assert not TxStatus.SENT.terminal
    for status in (TxStatus.ANSWERED, TxStatus.TIMEOUT, TxStatus.ERROR, TxStatus.CANCELLED):
        assert status.terminal


def test_validation_helpers_reject_wrong_types_and_required_empties() -> None:
    with pytest.raises(ValueError):
        check_host(1, allow_empty=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        check_host("", allow_empty=False)
    with pytest.raises(ValueError):
        check_path(None, allow_empty=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        check_path("", allow_empty=False)
    with pytest.raises(ValueError):
        check_peer_text(5)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        check_multicast_interface(12)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        check_host("x" * 254, allow_empty=True)
    for bad in ("@device", "\x1b", "\ufeffdevice", ".."):
        with pytest.raises(ValueError):
            check_host(bad, allow_empty=True)
    for bad in ("@path", "\ufeffpath", "a\x1bb"):
        with pytest.raises(ValueError):
            check_path(bad, allow_empty=True)


def test_chunk_frame_and_recorded_value_validation() -> None:
    with pytest.raises(ValueError):
        Chunk(bytearray(b"x"))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Chunk(b"x", cast(Any, "yes"))
    with pytest.raises(ValueError):
        Chunk(b"x", True, "bad\npeer")
    for value in (math.nan, math.inf, -math.inf):
        with pytest.raises(ValueError):
            RecordedValue(1, "s", value)


def test_peers_and_send_request_validation() -> None:
    with pytest.raises(ValueError):
        PeersChanged(cast(Any, ["127.0.0.1:1"]))
    with pytest.raises(ValueError):
        PeersChanged(("bad\x00peer",))
    info = TlsNegotiated(version="TLSv1.3", cipher="TLS_AES_256_GCM_SHA384")
    assert TlsNegotiatedChanged(info).negotiated == info
    assert TlsNegotiatedChanged().negotiated is None
    with pytest.raises(ValueError):
        TlsNegotiatedChanged(cast(Any, "TLSv1.3"))
    with pytest.raises(ValueError):
        ControlOp(kind=cast(Any, "dtr"), duration_ms=0)
    with pytest.raises(ValueError):
        ControlOp(kind=cast(Any, "break"), duration_ms=60_001)
    with pytest.raises(ValueError):
        SendRequest(0, b"x")
    with pytest.raises(ValueError):
        SendRequest(1, cast(Any, "x"))
    with pytest.raises(ValueError):
        SendRequest(1, b"x", at_ns=-1)
    with pytest.raises(ValueError):
        SendRequest(1, b"x", timeout_ms=0)
    with pytest.raises(ValueError):
        SendRequest(1, b"x", expect_response=True)
    with pytest.raises(ValueError):
        SendRequest(1, b"x", retries=101)
    with pytest.raises(ValueError):
        SendRequest(1, b"x", target="peer\nx")


def test_network_error_carries_the_key_and_permanence() -> None:
    error = NetworkError("network.error.cancelled", permanent=True)
    assert error.message_key == "network.error.cancelled"
    assert error.permanent
    assert str(error) == "network.error.cancelled"
