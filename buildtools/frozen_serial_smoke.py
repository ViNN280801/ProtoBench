"""Built-application Serial URL smoke with loopback-only I/O and bounded cleanup.

Run as ``python -m buildtools.frozen_serial_smoke [--program PATH]``. With no packaged
executable, the default invocation prints an explicit SKIP and exits successfully. An explicit
missing program is an error. Only loop:// and socket://127.0.0.1 endpoints are used.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import cast

from buildtools import package

ROOT = Path(__file__).resolve().parent.parent
CHECK_PREFIX = "CHECK-SERIAL-SMOKE "
IDENTITY_PREFIX = "CHECK-SERIAL-SMOKE-IDENTITY "
OUTPUT_PREFIX = "FROZEN-SERIAL-SMOKE "
PAYLOAD_HEX = "165b"


class FrozenSmokeError(RuntimeError):
    """A smoke exchange, its evidence or its cleanup did not meet the contract."""


class StaleBuildError(FrozenSmokeError):
    """A proven stale binary found before the exe stage; it must not be executed."""


class SmokeStage(Enum):
    TEST = "test"
    EXE = "exe"


@dataclass(frozen=True, slots=True)
class SmokeEvidence:
    scheme: str
    tx_hex: str
    rx_hex: str
    sent_at_ns: int | None
    received_at_ns: int | None
    closed: bool
    worker_alive: bool
    returncode: int
    build_id: str = ""
    expected_failure: bool = False
    server_hex: str = ""
    client_eof: bool = False

    def render(self) -> str:
        document = {
            "status": "EXPECTED-FAIL" if self.expected_failure else "OK",
            "scheme": self.scheme,
            "tx_hex": self.tx_hex,
            "rx_hex": self.rx_hex,
            "sent_at_ns": self.sent_at_ns,
            "received_at_ns": self.received_at_ns,
            "closed": self.closed,
            "worker_alive": self.worker_alive,
            "returncode": self.returncode,
            "build_id": self.build_id,
            "server_hex": self.server_hex,
            "client_eof": self.client_eof,
        }
        return OUTPUT_PREFIX + json.dumps(document, sort_keys=True)


@dataclass(frozen=True, slots=True)
class _ProcessResult:
    returncode: int
    stdout: str
    stderr: str
    elapsed_s: float


class _EchoServer:
    def __init__(self, payload: bytes, *, startup_timeout_s: float) -> None:
        self._payload = payload
        self.received = b""
        self.client_eof = False
        self.error: Exception | None = None
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(1)
        # The onefile process has to unpack before connecting. Keep the
        # independent five-second deadline for I/O after accept().
        self._listener.settimeout(startup_timeout_s)
        self.port = int(self._listener.getsockname()[1])
        self._thread = threading.Thread(target=self._run, name="frozen-smoke-echo", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            connection, _address = self._listener.accept()
            with connection:
                connection.settimeout(5.0)
                while len(self.received) < len(self._payload):
                    chunk = connection.recv(len(self._payload) - len(self.received))
                    if not chunk:
                        raise FrozenSmokeError("client disconnected before the payload arrived")
                    self.received += chunk
                connection.sendall(self.received)
                self.client_eof = connection.recv(1) == b""
        except Exception as exc:
            self.error = exc

    def close(self) -> None:
        self._listener.close()

    def finish(self) -> None:
        self.close()
        self._thread.join(6.0)
        if self._thread.is_alive():
            raise FrozenSmokeError("loopback server did not stop")
        if self.error is not None:
            raise FrozenSmokeError(f"loopback server failed: {self.error}")
        if self.received != self._payload or not self.client_eof:
            raise FrozenSmokeError("loopback server did not observe payload and client EOF")


def default_command() -> list[str]:
    """The default Nuitka build. Other executables require an explicit --program."""
    from buildtools import nuitka_build

    folder = nuitka_build.RELEASE / nuitka_build.folder_name(package.current_target())
    program = folder / package.exe_name()
    return [str(program)] if program.is_file() else []


def _settings(path: Path, url: str) -> None:
    text = f"[meta]\nformat = 1\n[serial]\nport = {json.dumps(url)}\n"
    path.write_text(text, encoding="utf-8")


def _environment(scratch: Path) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "HOME": str(scratch),
            "APPDATA": str(scratch),
            "XDG_CONFIG_HOME": str(scratch),
            "TMPDIR": str(scratch),
            "TEMP": str(scratch),
            "TMP": str(scratch),
            "QT_QPA_PLATFORM": "offscreen",
        }
    )
    source = str(ROOT / "src")
    env["PYTHONPATH"] = source + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def _run_process(
    command: Sequence[str], settings: Path, payload_hex: str, timeout_s: float
) -> _ProcessResult:
    started = time.perf_counter()
    try:
        process = subprocess.Popen(
            [
                *command,
                "--check-serial-smoke",
                "--settings-file",
                str(settings),
                "--payload-hex",
                payload_hex,
            ],
            cwd=settings.parent,
            env=_environment(settings.parent),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except OSError as exc:
        raise FrozenSmokeError(f"cannot start {command[0]}: {exc}") from exc
    try:
        stdout, stderr = process.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        process.kill()
        stdout, stderr = process.communicate()
        raise FrozenSmokeError(
            f"timed out after {timeout_s:.1f} s: {stdout[-500:]} {stderr[-500:]}"
        ) from exc
    return _ProcessResult(process.returncode, stdout, stderr, time.perf_counter() - started)


def _document(result: _ProcessResult) -> dict[str, object]:
    line = next((line for line in result.stdout.splitlines() if line.startswith(CHECK_PREFIX)), "")
    if not line:
        raise FrozenSmokeError(
            f"no structured smoke evidence (exit {result.returncode}):"
            f" {result.stdout[-500:]} {result.stderr[-500:]}"
        )
    try:
        loaded: object = json.loads(line[len(CHECK_PREFIX) :])
    except json.JSONDecodeError as exc:
        raise FrozenSmokeError("malformed structured smoke evidence") from exc
    if not isinstance(loaded, dict):
        raise FrozenSmokeError("smoke evidence is not an object")
    return cast(dict[str, object], loaded)


def _identity_process(command: Sequence[str], timeout_s: float) -> _ProcessResult:
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="frozen-identity-") as scratch:
        try:
            process = subprocess.Popen(
                [*command, "--check-serial-smoke-identity"],
                cwd=scratch,
                env=_environment(Path(scratch)),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        except OSError as exc:
            raise FrozenSmokeError(f"cannot start {command[0]}: {exc}") from exc
        try:
            stdout, stderr = process.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            stdout, stderr = process.communicate()
            raise FrozenSmokeError(f"identity probe timed out: {stdout} {stderr}") from exc
    return _ProcessResult(process.returncode, stdout, stderr, time.perf_counter() - started)


def check_identity(command: Sequence[str], stage: SmokeStage, timeout_s: float = 10.0) -> None:
    """Prove the binary is current before any port is opened."""
    result = _identity_process(command, timeout_s)
    line = next(
        (line for line in result.stdout.splitlines() if line.startswith(IDENTITY_PREFIX)), ""
    )
    build_id = ""
    if line:
        try:
            document: object = json.loads(line[len(IDENTITY_PREFIX) :])
        except json.JSONDecodeError:
            document = None
        if isinstance(document, dict):
            document = cast(dict[str, object], document)
            candidate = document.get("build_id")
            build_id = candidate if isinstance(candidate, str) else ""
    expected = package.source_revision()
    if not expected or expected == "unknown" or (line and (not build_id or build_id == "unknown")):
        raise FrozenSmokeError("unknown frozen build identity")
    if build_id == expected:
        return
    if not line and result.returncode == 2:
        message = "stale frozen build with a legacy entry"
        if stage is SmokeStage.TEST:
            raise StaleBuildError(message)
        raise FrozenSmokeError(message)
    if build_id and build_id != "unknown":
        message = f"stale frozen build {build_id}"
        if stage is SmokeStage.TEST:
            raise StaleBuildError(message)
        raise FrozenSmokeError(message)
    raise FrozenSmokeError("unknown frozen build identity")


def _int(document: dict[str, object], name: str) -> int | None:
    value = document.get(name)
    if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
        raise FrozenSmokeError(f"invalid {name} in smoke evidence")
    return value


def _positive(result: _ProcessResult, scheme: str) -> SmokeEvidence:
    document = _document(result)
    tx_hex = str(document.get("tx_hex", ""))
    rx_hex = str(document.get("rx_hex", ""))
    if (
        result.returncode != 0
        or document.get("status") != "OK"
        or document.get("scheme") != scheme
        or tx_hex != PAYLOAD_HEX
        or rx_hex != PAYLOAD_HEX
        or document.get("closed") is not True
        or document.get("worker_alive") is not False
        or document.get("build_id") != package.source_revision()
    ):
        raise FrozenSmokeError(f"failed smoke evidence: {document} {result.stderr[-500:]}")
    return SmokeEvidence(
        scheme=scheme,
        tx_hex=tx_hex,
        rx_hex=rx_hex,
        sent_at_ns=_int(document, "sent_at_ns"),
        received_at_ns=_int(document, "received_at_ns"),
        closed=True,
        worker_alive=False,
        returncode=result.returncode,
        build_id=package.source_revision(),
    )


def _expected_failure(result: _ProcessResult, scheme: str) -> SmokeEvidence:
    document = _document(result)
    if (
        result.returncode == 0
        or document.get("status") != "ERROR"
        or document.get("build_id") != package.source_revision()
    ):
        raise FrozenSmokeError(f"startup failure was not reported: {document}")
    return SmokeEvidence(
        scheme=scheme,
        tx_hex=str(document.get("tx_hex", "")),
        rx_hex=str(document.get("rx_hex", "")),
        sent_at_ns=None,
        received_at_ns=None,
        closed=bool(document.get("closed", False)),
        worker_alive=bool(document.get("worker_alive", False)),
        returncode=result.returncode,
        build_id=package.source_revision(),
        expected_failure=True,
    )


def _run_loop(command: Sequence[str], timeout_s: float) -> SmokeEvidence:
    with tempfile.TemporaryDirectory(prefix="frozen-loop-") as scratch:
        settings = Path(scratch) / "loop.ini"
        _settings(settings, "loop://")
        return _positive(_run_process(command, settings, PAYLOAD_HEX, timeout_s), "loop")


def _run_socket(command: Sequence[str], timeout_s: float) -> SmokeEvidence:
    server = _EchoServer(bytes.fromhex(PAYLOAD_HEX), startup_timeout_s=timeout_s)
    try:
        with tempfile.TemporaryDirectory(prefix="frozen-socket-") as scratch:
            settings = Path(scratch) / "socket.ini"
            _settings(settings, f"socket://127.0.0.1:{server.port}")
            found = _positive(_run_process(command, settings, PAYLOAD_HEX, timeout_s), "socket")
    finally:
        server.finish()
    return replace(found, server_hex=server.received.hex(), client_eof=server.client_eof)


def _run_malformed(command: Sequence[str], timeout_s: float) -> SmokeEvidence:
    with tempfile.TemporaryDirectory(prefix="frozen-malformed-") as scratch:
        settings = Path(scratch) / "malformed.ini"
        _settings(settings, "loop://")
        result = _run_process(command, settings, "not-hex", timeout_s)
        return _expected_failure(result, "loop")


def _run_unsupported(command: Sequence[str], timeout_s: float) -> SmokeEvidence:
    with tempfile.TemporaryDirectory(prefix="frozen-unsupported-") as scratch:
        settings = Path(scratch) / "unsupported.ini"
        _settings(settings, "socket://192.0.2.1:9")
        result = _run_process(command, settings, PAYLOAD_HEX, timeout_s)
        return _expected_failure(result, "socket")


def run(
    command: Sequence[str], timeout_s: float = 10.0, *, stage: SmokeStage = SmokeStage.EXE
) -> tuple[SmokeEvidence, ...]:
    """Run loop, socket, malformed-input and unsupported-endpoint smoke cases."""
    if not command:
        raise FrozenSmokeError("no packaged ProtoBench executable exists")
    check_identity(command, stage, timeout_s)
    return (
        _run_loop(command, timeout_s),
        _run_socket(command, timeout_s),
        _run_malformed(command, timeout_s),
        _run_unsupported(command, timeout_s),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--program", type=Path, help="packaged ProtoBench executable")
    parser.add_argument("--timeout", type=float, default=10.0, help="seconds per process")
    parser.add_argument(
        "--test-stage", action="store_true", help="skip a proven stale pre-exe build"
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    command = [str(args.program)] if args.program is not None else default_command()
    if not command:
        print("FROZEN-SERIAL-SMOKE SKIP no packaged ProtoBench executable exists")
        return 0
    try:
        evidence = run(
            command,
            timeout_s=args.timeout,
            stage=SmokeStage.TEST if args.test_stage else SmokeStage.EXE,
        )
    except StaleBuildError as exc:
        print(f"FROZEN-SERIAL-SMOKE STALE {exc}")
        return 0
    except FrozenSmokeError as exc:
        print(f"FROZEN-SERIAL-SMOKE FAILED {exc}")
        return 1
    for found in evidence:
        print(found.render())
    return 0


if __name__ == "__main__":
    sys.exit(main())
