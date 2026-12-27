"""The real packaged application, skipped explicitly when no build exists."""

from __future__ import annotations

import pytest

from buildtools import frozen_serial_smoke, package

COMMAND = frozen_serial_smoke.default_command()
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not COMMAND, reason="no packaged ProtoBench executable exists"),
]


def test_packaged_loop_and_socket_exchanges() -> None:
    try:
        loop, socket, malformed, unsupported = frozen_serial_smoke.run(
            COMMAND, timeout_s=60.0, stage=frozen_serial_smoke.SmokeStage.TEST
        )
    except frozen_serial_smoke.StaleBuildError as exc:
        pytest.skip(str(exc))

    assert loop.build_id == socket.build_id == package.source_revision()
    assert loop.tx_hex == loop.rx_hex == "165b" and loop.closed
    assert not loop.worker_alive
    assert socket.tx_hex == socket.rx_hex == socket.server_hex == "165b"
    assert socket.client_eof and socket.closed and not socket.worker_alive
    assert malformed.expected_failure and malformed.returncode != 0
    assert unsupported.expected_failure and unsupported.returncode != 0
