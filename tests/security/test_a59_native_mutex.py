"""Deterministic contention for the shared native file-dialog registry mutex."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from security.a59_native_mutex import HELD_ENV, native_registry_mutex
from security.test_a59_main import (
    FILE_DIALOG_REGISTRY,
    RegistrySnapshot,
    file_dialog_value,
    registry_snapshot,
    restore_registry,
)

NESTED_MUTEX = textwrap.dedent(
    """
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path.cwd() / "tests"))
    from security.a59_native_mutex import native_registry_mutex

    with native_registry_mutex():
        pass
    """
)

FIRST_PROCESS = textwrap.dedent(
    """
    import sys, time, winreg
    from pathlib import Path
    sys.path.insert(0, str(Path.cwd() / "tests"))
    from security.a59_native_mutex import native_registry_mutex
    from security.test_a59_main import (
        FILE_DIALOG_REGISTRY,
        registry_snapshot,
        restore_registry,
        write_dialog_payload,
    )
    from security.test_a59_qt_files import run as run_a59

    ready, attempt, release, acquired, payload, marker, nested = map(Path, sys.argv[1:8])
    with native_registry_mutex():
        before = registry_snapshot()
        try:
            write_dialog_payload(marker)
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, FILE_DIALOG_REGISTRY) as key:
                found = winreg.QueryValueEx(key, "history")
            payload.write_text(repr(found), encoding="utf-8")
            done = run_a59(nested.read_text(encoding="utf-8"))
            assert done.returncode == 0, done.stderr[-1000:]
            ready.touch()
            deadline = time.monotonic() + 20
            while not attempt.exists():
                assert not acquired.exists(), "the second process did not wait"
                if time.monotonic() > deadline:
                    raise TimeoutError("the second process never attempted the mutex")
                time.sleep(0.01)
            assert not acquired.exists(), "the second process did not wait"
        finally:
            restore_registry(FILE_DIALOG_REGISTRY, before)
            assert registry_snapshot() == before
            release.write_text(str(time.perf_counter()), encoding="utf-8")
    """
)

SECOND_PROCESS = textwrap.dedent(
    """
    import sys, time, winreg
    from pathlib import Path
    sys.path.insert(0, str(Path.cwd() / "tests"))
    from security.a59_native_mutex import native_registry_mutex
    from security.test_a59_main import FILE_DIALOG_REGISTRY

    attempt, acquired, payload, marker = map(Path, sys.argv[1:5])
    attempt.write_text(str(time.perf_counter()), encoding="utf-8")
    with native_registry_mutex():
        acquired.write_text(str(time.perf_counter()), encoding="utf-8")
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, FILE_DIALOG_REGISTRY) as key:
                current = repr(winreg.QueryValueEx(key, "history"))
        except FileNotFoundError:
            current = ""
        assert current != payload.read_text(encoding="utf-8")
        assert not marker.exists(), "the second process consumed the first payload"
    """
)


def environment() -> dict[str, str]:
    return dict(os.environ, QT_QPA_PLATFORM="offscreen")


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_registry_helpers_fail_closed_off_windows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, platform: str
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.delenv(HELD_ENV, raising=False)
    with native_registry_mutex():
        pass
    assert registry_snapshot(str(tmp_path)) is None
    restore_registry(str(tmp_path), RegistrySnapshot({}, {}))
    with pytest.raises(RuntimeError, match="Windows"):
        file_dialog_value("lastVisited")


def test_reentrant_mutex_on_windows_skips_native_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv(HELD_ENV, "1")
    with native_registry_mutex():
        assert os.environ.get(HELD_ENV) == "1"
    assert os.environ.get(HELD_ENV) == "1"


@pytest.mark.skipif(sys.platform != "win32", reason="the native registry exists on Windows only")
def test_second_process_waits_and_cannot_consume_the_first_payload(tmp_path: Path) -> None:
    with native_registry_mutex():
        before = registry_snapshot()
    ready = tmp_path / "ready"
    attempt = tmp_path / "attempt"
    release = tmp_path / "release"
    acquired = tmp_path / "acquired"
    payload = tmp_path / "payload"
    marker = tmp_path / "PWNED"
    nested = tmp_path / "nested.py"
    nested.write_text(NESTED_MUTEX, encoding="utf-8")
    first = subprocess.Popen(
        [
            sys.executable,
            "-c",
            FIRST_PROCESS,
            str(ready),
            str(attempt),
            str(release),
            str(acquired),
            str(payload),
            str(marker),
            str(nested),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=environment(),
    )
    try:
        deadline = time.monotonic() + 30
        while not ready.exists():
            if first.poll() is not None:
                out, err = first.communicate()
                raise AssertionError(f"first process exited early:\n{out}\n{err}")
            if time.monotonic() > deadline:
                raise TimeoutError("first process did not reach its critical section")
            time.sleep(0.01)

        second = subprocess.run(
            [
                sys.executable,
                "-c",
                SECOND_PROCESS,
                str(attempt),
                str(acquired),
                str(payload),
                str(marker),
            ],
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
            env=environment(),
        )
        assert second.returncode == 0, second.stderr[-2000:]
        out, err = first.communicate(timeout=45)
        assert first.returncode == 0, err[-2000:]

        attempt_time = float(attempt.read_text(encoding="utf-8"))
        release_time = float(release.read_text(encoding="utf-8"))
        acquired_time = float(acquired.read_text(encoding="utf-8"))
        assert attempt_time < release_time < acquired_time
        assert not marker.exists()
    finally:
        if first.poll() is None:
            first.kill()
            first.communicate()
        with native_registry_mutex():
            restore_registry(FILE_DIALOG_REGISTRY, before)
            assert registry_snapshot() == before
