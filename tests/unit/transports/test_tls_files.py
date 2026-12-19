"""Bounded PEM reads, symlink/FIFO/replacement refusal and the owner-only snapshot."""

from __future__ import annotations

import errno
import os
import stat
import sys
from pathlib import Path

import pytest
from support import needs_symlinks

from protobench.domain.network import NetworkError
from protobench.infrastructure.transports.tcp import tls_files
from protobench.infrastructure.transports.tcp.tls_files import (
    MAX_PEM_BYTES,
    private_snapshot,
    read_pem_bytes,
)

FIXTURES = Path(__file__).resolve().parents[2] / "data" / "tls"


def test_fixture_files_are_read_as_bytes() -> None:
    data = read_pem_bytes(str(FIXTURES / "ca.pem"))
    assert data.startswith(b"-----BEGIN CERTIFICATE-----")
    assert data == (FIXTURES / "ca.pem").read_bytes()
    assert len(read_pem_bytes(str(FIXTURES / "server.key"))) < 4096


def test_missing_empty_and_directory_paths_are_refused(tmp_path: Path) -> None:
    with pytest.raises(NetworkError) as found:
        read_pem_bytes("")
    assert found.value.message_key == "network.error.tls_file_required"
    assert found.value.permanent
    with pytest.raises(NetworkError) as found:
        read_pem_bytes(str(tmp_path / "absent.pem"))
    assert found.value.message_key == "network.error.tls_file_unreadable"
    with pytest.raises(NetworkError) as found:
        read_pem_bytes(str(tmp_path))
    assert found.value.message_key == "network.error.tls_file_not_regular"


def test_size_limit_is_exact_and_the_cap_is_16_mib(tmp_path: Path) -> None:
    assert MAX_PEM_BYTES == 16 * 1024 * 1024
    exact = tmp_path / "exact.pem"
    exact.write_bytes(b"x" * 64)
    assert read_pem_bytes(str(exact), limit=64) == b"x" * 64
    over = tmp_path / "over.pem"
    over.write_bytes(b"x" * 65)
    with pytest.raises(NetworkError) as found:
        read_pem_bytes(str(over), limit=64)
    assert found.value.message_key == "network.error.tls_file_too_large"
    huge = tmp_path / "huge.pem"
    with huge.open("wb") as handle:
        handle.truncate(MAX_PEM_BYTES + 1)
    with pytest.raises(NetworkError) as found:
        read_pem_bytes(str(huge))
    assert found.value.message_key == "network.error.tls_file_too_large"


@needs_symlinks
def test_symlinked_pem_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "real.pem"
    target.write_bytes(b"data")
    link = tmp_path / "link.pem"
    link.symlink_to(target)
    with pytest.raises(NetworkError) as found:
        read_pem_bytes(str(link))
    assert found.value.message_key == "network.error.tls_file_symlink"
    assert found.value.permanent


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX named pipes only")
def test_fifo_is_refused_without_blocking(tmp_path: Path) -> None:
    make_fifo = getattr(os, "mkfifo", None)
    if make_fifo is None:
        pytest.skip("named pipes are unavailable")
    fifo = tmp_path / "pipe.pem"
    make_fifo(fifo)
    with pytest.raises(NetworkError) as found:
        read_pem_bytes(str(fifo))
    assert found.value.message_key == "network.error.tls_file_not_regular"


def test_replaced_file_between_check_and_open_is_detected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "cert.pem"
    path.write_bytes(b"data")
    monkeypatch.setattr(tls_files, "_inspect_before_open", lambda _path: (0, 1))
    with pytest.raises(NetworkError) as found:
        read_pem_bytes(str(path))
    assert found.value.message_key == "network.error.tls_file_replaced"


def test_private_snapshot_is_owner_only_and_removed() -> None:
    with private_snapshot({"cert.pem": b"cert", "key.pem": b"key"}) as directory:
        cert = directory / "cert.pem"
        assert cert.read_bytes() == b"cert"
        if sys.platform != "win32":
            assert stat.S_IMODE(directory.stat().st_mode) == 0o700
            assert stat.S_IMODE(cert.stat().st_mode) == 0o600
    assert not directory.exists()


def test_private_snapshot_refuses_path_escapes_and_cleans_up() -> None:
    for name in ("", "../escape", "sub/dir", "..", "."):
        with pytest.raises(ValueError):
            with private_snapshot({name: b"x"}):
                pass


def test_pem_read_maps_open_fstat_and_read_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "cert.pem"
    path.write_bytes(b"data")
    state = {"code": errno.ELOOP}
    real_open = os.open

    def failing_open(target: object, flags: int, *args: object, **kwargs: object) -> int:
        if str(target) == str(path):
            raise OSError(state["code"], "injected")
        return real_open(str(target), flags, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", failing_open)
    with pytest.raises(NetworkError) as found:
        read_pem_bytes(str(path))
    assert found.value.message_key == "network.error.tls_file_symlink"
    state["code"] = errno.EIO
    with pytest.raises(NetworkError) as found:
        read_pem_bytes(str(path))
    assert found.value.message_key == "network.error.tls_file_unreadable"
    monkeypatch.undo()

    def failing_fstat(_fd: int) -> os.stat_result:
        raise OSError("fstat failed")

    monkeypatch.setattr(os, "fstat", failing_fstat)
    with pytest.raises(NetworkError) as found:
        read_pem_bytes(str(path))
    assert found.value.message_key == "network.error.tls_file_unreadable"
    monkeypatch.undo()

    fifo_mode = stat.S_IFIFO | 0o600
    monkeypatch.setattr(
        os, "fstat", lambda _fd: os.stat_result((fifo_mode, 1, 1, 1, 0, 0, 4, 0, 0, 0))
    )
    with pytest.raises(NetworkError) as found:
        read_pem_bytes(str(path))
    assert found.value.message_key == "network.error.tls_file_not_regular"
    monkeypatch.undo()

    def failing_read(_fd: int, _size: int) -> bytes:
        raise OSError("read failed")

    monkeypatch.setattr(os, "read", failing_read)
    with pytest.raises(NetworkError) as found:
        read_pem_bytes(str(path))
    assert found.value.message_key == "network.error.tls_file_unreadable"
    monkeypatch.undo()


def test_pem_read_rejects_a_file_that_grows_past_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "grow.pem"
    path.write_bytes(b"0123456789")
    monkeypatch.setattr(tls_files, "_inspect_before_open", lambda _path: (0, 0))
    regular = stat.S_IFREG | 0o600
    monkeypatch.setattr(
        os, "fstat", lambda _fd: os.stat_result((regular, 0, 0, 1, 0, 0, 0, 0, 0, 0))
    )
    with pytest.raises(NetworkError) as found:
        read_pem_bytes(str(path), limit=4)
    assert found.value.message_key == "network.error.tls_file_too_large"


def test_private_snapshot_survives_a_failed_chmod(monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(_path: object, _mode: int) -> None:
        raise OSError("chmod denied")

    monkeypatch.setattr(os, "chmod", denied)
    with private_snapshot({"ca.pem": b"pem"}) as directory:
        assert (directory / "ca.pem").read_bytes() == b"pem"
    assert not directory.exists()
