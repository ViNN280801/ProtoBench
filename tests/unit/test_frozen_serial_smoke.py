"""Generated entry and external frozen Serial smoke harness."""

from __future__ import annotations

import runpy
import socket
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import cast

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


def test_echo_listener_allows_the_onefile_startup_budget() -> None:
    server = frozen_serial_smoke._EchoServer(b"ok", startup_timeout_s=60.0)
    try:
        with socket.create_connection(("127.0.0.1", server.port), timeout=2) as client:
            client.sendall(b"ok")
            with client.makefile("rb") as response:
                assert response.read(2) == b"ok"
        assert server._listener.gettimeout() == 60.0
    finally:
        server.finish()


def test_default_smoke_uses_only_nuitka(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from buildtools import nuitka_build

    monkeypatch.setattr(package, "RELEASE", tmp_path / "legacy")
    monkeypatch.setattr(nuitka_build, "RELEASE", tmp_path / "onefile")
    target = package.current_target()
    legacy = package.RELEASE / target.folder / package.exe_name()
    legacy.parent.mkdir(parents=True)
    legacy.touch()
    assert frozen_serial_smoke.default_command() == []
    program = nuitka_build.RELEASE / nuitka_build.folder_name(target) / package.exe_name()
    program.parent.mkdir(parents=True)
    program.touch()
    assert frozen_serial_smoke.default_command() == [str(program)]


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


@pytest.mark.parametrize("build_id", ("", "unknown"))
def test_unknown_equality_is_a_hard_failure_in_both_stages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, build_id: str
) -> None:
    command = [sys.executable, str(identity_entry(tmp_path, build_id))]
    monkeypatch.setattr(package, "source_revision", lambda: build_id)

    for stage in (frozen_serial_smoke.SmokeStage.TEST, frozen_serial_smoke.SmokeStage.EXE):
        with pytest.raises(frozen_serial_smoke.FrozenSmokeError, match="unknown"):
            frozen_serial_smoke.check_identity(command, stage)


def test_current_identity_is_required_before_exchange(tmp_path: Path) -> None:
    command = [sys.executable, str(generated_entry(tmp_path))]
    frozen_serial_smoke.check_identity(command, frozen_serial_smoke.SmokeStage.TEST)
    evidence = frozen_serial_smoke.run(command)

    assert all(found.build_id == package.source_revision() for found in evidence)


def generated_scheme(tmp_path: Path) -> Callable[[str], str]:
    namespace = runpy.run_path(str(generated_entry(tmp_path)), run_name="frozen_smoke_test")
    return cast(Callable[[str], str], namespace["_scheme"])


@pytest.mark.parametrize("url", ("socket://127.0.0.1:9", "socket://[::1]:9"))
def test_generated_socket_scheme_accepts_numeric_loopback(tmp_path: Path, url: str) -> None:
    assert generated_scheme(tmp_path)(url) == "socket"


@pytest.mark.parametrize(
    "url",
    ("socket://localhost:9", "socket://192.0.2.1:9", "socket://[2001:db8::1]:9"),
)
def test_generated_socket_scheme_rejects_names_and_non_loopback_without_dns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    def no_dns(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("DNS resolution is forbidden")

    monkeypatch.setattr(socket, "getaddrinfo", no_dns)
    with pytest.raises(ValueError, match="loopback-only"):
        generated_scheme(tmp_path)(url)
