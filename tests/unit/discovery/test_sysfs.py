"""Bounded regular-file reads and hostile sysfs attribute handling."""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path
from typing import Any, NoReturn

import pytest

from protobench.infrastructure.discovery.sysfs import MAX_ATTR, MAX_BINARY, Sysfs

pytestmark = pytest.mark.unit


def refuse_open(*args: object, **kwargs: object) -> NoReturn:
    raise AssertionError("a special attribute was opened")


def with_type(info: os.stat_result, file_type: int) -> os.stat_result:
    fields = list(info)
    fields[0] = file_type | stat.S_IMODE(info.st_mode)
    return os.stat_result(fields)


def test_oversized_attributes_use_exact_read_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text_path = tmp_path / "text"
    text_path.write_bytes(b"x" * (MAX_ATTR + 500))
    binary_path = tmp_path / "binary"
    binary_path.write_bytes(b"y" * (MAX_BINARY + 500))
    real_open = os.open
    real_read = os.read
    open_flags: list[int] = []
    read_sizes: list[int] = []

    def measured_open(path: Any, flags: int, mode: int = 0o777) -> int:
        open_flags.append(flags)
        return real_open(path, flags, mode)

    def measured_read(fd: int, size: int) -> bytes:
        read_sizes.append(size)
        return real_read(fd, size)

    monkeypatch.setattr(os, "open", measured_open)
    monkeypatch.setattr(os, "read", measured_read)
    fs = Sysfs(tmp_path)

    assert fs.text(text_path) == "x" * MAX_ATTR
    assert fs.lines(text_path) == ["x" * MAX_ATTR]
    assert fs.binary(binary_path) == b"y" * MAX_BINARY
    assert read_sizes == [MAX_ATTR, MAX_ATTR, MAX_BINARY]
    assert len(open_flags) == 3
    nonblocking = getattr(os, "O_NONBLOCK", 0)
    assert all(flags & nonblocking == nonblocking for flags in open_flags)


@pytest.mark.parametrize("file_type", [stat.S_IFCHR, stat.S_IFIFO])
@pytest.mark.parametrize(("method", "expected"), [("text", ""), ("lines", []), ("binary", b"")])
def test_special_attributes_are_rejected_before_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    expected: object,
    file_type: int,
) -> None:
    path = tmp_path / "attribute"
    path.write_bytes(b"hostile")
    real_stat = Path.stat

    def special_stat(self: Path) -> os.stat_result:
        found = real_stat(self)
        return with_type(found, file_type) if self == path else found

    monkeypatch.setattr(Path, "stat", special_stat)
    monkeypatch.setattr(Path, "open", refuse_open)
    monkeypatch.setattr(os, "open", refuse_open)

    assert getattr(Sysfs(tmp_path), method)(path) == expected


@pytest.mark.parametrize(("method", "expected"), [("text", ""), ("lines", []), ("binary", b"")])
def test_symlink_loop_is_empty_without_an_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, expected: object
) -> None:
    path = tmp_path / "attribute"
    real_stat = Path.stat

    def loop_stat(self: Path) -> os.stat_result:
        if self == path:
            raise OSError(errno.ELOOP, "too many symbolic links", str(self))
        return real_stat(self)

    monkeypatch.setattr(Path, "stat", loop_stat)
    monkeypatch.setattr(Path, "open", refuse_open)
    monkeypatch.setattr(os, "open", refuse_open)

    assert getattr(Sysfs(tmp_path), method)(path) == expected


def test_descriptor_replaced_by_a_special_file_is_closed_without_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "attribute"
    path.write_bytes(b"regular")
    real_fstat = os.fstat
    real_close = os.close
    closed: list[int] = []

    def special_fstat(fd: int) -> os.stat_result:
        return with_type(real_fstat(fd), stat.S_IFIFO)

    def measured_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(os, "fstat", special_fstat)
    monkeypatch.setattr(os, "read", refuse_open)
    monkeypatch.setattr(os, "close", measured_close)
    monkeypatch.setattr(Path, "open", refuse_open)

    assert Sysfs(tmp_path).text(path) == ""
    assert len(closed) == 1
