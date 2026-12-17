"""Profile import refuses special files before any attempt to open them."""

from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import NoReturn

import pytest

from protobench.infrastructure.profile_ini import IniProfileFile, read_limited


def refuse_open(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test immediately if production code opens ``path``."""

    def guarded(self: Path, *args: object, **kwargs: object) -> NoReturn:
        raise AssertionError(f"special file was opened: {self}")

    monkeypatch.setattr(Path, "open", guarded)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes")
def test_selected_fifo_is_rejected_before_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fifo = tmp_path / "profile.ini"
    mkfifo = getattr(os, "mkfifo", None)
    if mkfifo is None:
        pytest.skip("no named pipes")
    mkfifo(fifo)
    refuse_open(fifo, monkeypatch)

    with pytest.raises(OSError) as found:
        IniProfileFile().load(fifo)

    assert found.value.errno == errno.EINVAL


def test_directory_is_rejected_before_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "profile.ini"
    folder.mkdir()
    refuse_open(folder, monkeypatch)

    with pytest.raises(OSError) as found:
        read_limited(folder)

    assert found.value.errno == errno.EISDIR


@pytest.mark.skipif(not Path("/dev/null").exists(), reason="no device nodes")
def test_device_is_rejected_before_open(monkeypatch: pytest.MonkeyPatch) -> None:
    device = Path("/dev/null")
    refuse_open(device, monkeypatch)

    with pytest.raises(OSError) as found:
        read_limited(device)

    assert found.value.errno == errno.EINVAL


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes")
def test_symlink_to_fifo_is_rejected_before_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fifo = tmp_path / "target"
    mkfifo = getattr(os, "mkfifo", None)
    if mkfifo is None:
        pytest.skip("no named pipes")
    mkfifo(fifo)
    link = tmp_path / "profile.ini"
    link.symlink_to(fifo)
    refuse_open(link, monkeypatch)

    with pytest.raises(OSError) as found:
        IniProfileFile().load(link)

    assert found.value.errno == errno.EINVAL
