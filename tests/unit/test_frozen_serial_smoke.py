"""Generated entry and external frozen Serial smoke harness."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from buildtools import frozen_serial_smoke, package

pytestmark = pytest.mark.unit
PAYLOAD = "165b"


def generated_entry(tmp_path: Path) -> Path:
    path = tmp_path / "protobench_entry.py"
    path.write_text(package.generated_entry(), encoding="utf-8")
    return path


def test_generated_entry_keeps_normal_main_and_has_explicit_smoke_mode() -> None:
    text = package.generated_entry()
    assert "--check-serial-smoke" in text
    assert "from protobench.app import main" in text
    assert "sys.exit(main())" in text


def test_source_entry_exchanges_loop_and_socket_and_fails_promptly(tmp_path: Path) -> None:
    evidence = frozen_serial_smoke.run([sys.executable, str(generated_entry(tmp_path))])

    loop, socket, malformed, unsupported = evidence
    assert loop.scheme == "loop" and loop.tx_hex == loop.rx_hex == PAYLOAD
    assert loop.closed and not loop.worker_alive
    assert loop.sent_at_ns is not None and loop.received_at_ns is not None
    assert socket.scheme == "socket" and socket.tx_hex == socket.rx_hex == PAYLOAD
    assert socket.server_hex == PAYLOAD and socket.client_eof
    assert socket.closed and not socket.worker_alive
    assert malformed.expected_failure and malformed.returncode != 0
    assert unsupported.expected_failure and unsupported.returncode != 0


def test_missing_build_is_an_explicit_skip(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(frozen_serial_smoke, "default_command", lambda: [])
    assert frozen_serial_smoke.main([]) == 0
    assert "SKIP" in capsys.readouterr().out


def test_harness_kills_a_hung_startup(tmp_path: Path) -> None:
    script = tmp_path / "hung.py"
    script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")

    started = time.perf_counter()
    with pytest.raises(frozen_serial_smoke.FrozenSmokeError, match="timed out"):
        frozen_serial_smoke.run([sys.executable, str(script)], timeout_s=0.1)
    assert time.perf_counter() - started < 3.0


def identity_entry(tmp_path: Path, build_id: str) -> Path:
    path = tmp_path / f"entry-{build_id or 'unknown'}.py"
    current = package.source_revision()
    path.write_text(package.generated_entry().replace(repr(current), repr(build_id)), "utf-8")
    return path


def test_stale_identity_is_skipped_only_in_test_stage(tmp_path: Path) -> None:
    command = [
        sys.executable,
        str(identity_entry(tmp_path, "83f493a5133cf0243f18d1371fe0b488397f1087")),
    ]

    with pytest.raises(frozen_serial_smoke.StaleBuildError, match="stale"):
        frozen_serial_smoke.check_identity(command, frozen_serial_smoke.SmokeStage.TEST)
    with pytest.raises(frozen_serial_smoke.FrozenSmokeError, match="stale"):
        frozen_serial_smoke.check_identity(command, frozen_serial_smoke.SmokeStage.EXE)


def test_unknown_identity_is_a_hard_failure_in_both_stages(tmp_path: Path) -> None:
    command = [sys.executable, str(identity_entry(tmp_path, ""))]

    for stage in (frozen_serial_smoke.SmokeStage.TEST, frozen_serial_smoke.SmokeStage.EXE):
        with pytest.raises(frozen_serial_smoke.FrozenSmokeError, match="unknown"):
            frozen_serial_smoke.check_identity(command, stage)


def test_current_identity_is_required_before_exchange(tmp_path: Path) -> None:
    command = [sys.executable, str(generated_entry(tmp_path))]
    frozen_serial_smoke.check_identity(command, frozen_serial_smoke.SmokeStage.TEST)
    evidence = frozen_serial_smoke.run(command)

    assert all(found.build_id == package.source_revision() for found in evidence)
