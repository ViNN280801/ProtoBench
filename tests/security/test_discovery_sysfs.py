"""Native Linux sysfs cases for the Astra Linux SE 1.7.11 platform gate."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import NoReturn

import pytest

from protobench.infrastructure.discovery.sysfs import Sysfs

pytestmark = [
    pytest.mark.security,
    pytest.mark.skipif(
        sys.platform != "linux", reason="native Linux case for the Astra Linux SE 1.7.11 gate"
    ),
]


def refuse_open(*args: object, **kwargs: object) -> NoReturn:
    raise AssertionError("a special attribute was opened")


def run_with_watchdog(script: str, path: Path) -> None:
    try:
        done = subprocess.run(
            [sys.executable, "-c", textwrap.dedent(script), str(path)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AssertionError("a sysfs attribute read blocked") from exc
    assert done.returncode == 0, f"stdout:\n{done.stdout}\nstderr:\n{done.stderr}"


def test_native_linux_fifo_attribute_does_not_block(tmp_path: Path) -> None:
    path = tmp_path / "attribute"
    mkfifo = getattr(os, "mkfifo", None)
    if mkfifo is None:
        pytest.skip("os.mkfifo is unavailable on this platform")
    mkfifo(path)

    run_with_watchdog(
        """
        import sys
        from pathlib import Path
        from protobench.infrastructure.discovery.sysfs import Sysfs

        path = Path(sys.argv[1])
        fs = Sysfs("/")
        assert fs.text(path) == ""
        assert fs.lines(path) == []
        assert fs.binary(path) == b""
        """,
        path,
    )


def test_native_linux_character_device_symlink_is_never_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "attribute"
    path.symlink_to("/dev/zero")
    monkeypatch.setattr(Path, "open", refuse_open)
    monkeypatch.setattr(os, "open", refuse_open)
    fs = Sysfs("/")

    assert fs.text(path) == ""
    assert fs.lines(path) == []
    assert fs.binary(path) == b""


def test_native_linux_symlink_loop_is_empty_without_an_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.symlink_to(second)
    second.symlink_to(first)
    monkeypatch.setattr(Path, "open", refuse_open)
    monkeypatch.setattr(os, "open", refuse_open)
    fs = Sysfs("/")

    assert fs.text(first) == ""
    assert fs.lines(first) == []
    assert fs.binary(first) == b""
