"""Native POSIX PTY integration for the user's later Linux/Astra verification."""

from __future__ import annotations

import os
import select
import sys

import pytest

from protobench import lazy
from protobench.domain.serial import SerialSettings
from protobench.infrastructure.transports.serial.backend import PySerialBackend

pytestmark = pytest.mark.skipif(
    os.name != "posix" or not hasattr(os, "openpty"),
    reason="PTY integration requires POSIX openpty and a native pyserial POSIX backend",
)


def test_native_pty_pair_exchanges_both_directions() -> None:
    openpty = getattr(os, "openpty", None)
    if openpty is None:
        pytest.skip("os.openpty is unavailable on this platform")
    master, slave = openpty()
    path = os.ttyname(slave)
    backend = PySerialBackend(
        SerialSettings(port=path, exclusive=False), lazy.serial, platform=sys.platform
    )
    try:
        backend.open()
        backend.write(b"AB", 1.0)
        ready, _writable, _exceptional = select.select([master], [], [], 1.0)
        assert ready
        assert os.read(master, 2) == b"AB"

        os.write(master, b"CD")
        chunk = backend.read(2, 1.0)
        assert chunk is not None and chunk.data == b"CD"
        assert backend.read(0, 0) is None
    finally:
        backend.close()
        os.close(master)
        os.close(slave)
