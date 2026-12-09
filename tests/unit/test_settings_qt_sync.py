"""``QSettingsStore.sync`` after a failed save: the file decides, not the sticky status."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings

from protobench.application.ports import SyncStatus
from protobench.infrastructure import settings_qt
from protobench.infrastructure.settings_qt import QSettingsStore


@pytest.fixture
def folder(tmp_path: Path) -> Iterator[Path]:
    """A folder that tests make read-only; its mode is restored afterwards."""
    found = tmp_path / "cfg"
    found.mkdir()
    yield found
    found.chmod(stat.S_IRWXU)
    for leftover in found.iterdir():
        leftover.chmod(stat.S_IRUSR | stat.S_IWUSR)


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")
def test_a_sticky_access_error_stops_once_the_file_is_written(folder: Path) -> None:
    ini = folder / "s.ini"
    store = QSettingsStore(ini)
    store.write("ui/theme", "light")
    assert store.sync() is SyncStatus.OK
    folder.chmod(0o555)
    store.write("ui/theme", "dark")
    assert store.sync() is SyncStatus.ACCESS_ERROR
    assert store.sync() is SyncStatus.ACCESS_ERROR  # still not on disk
    folder.chmod(0o755)
    assert store.sync() is SyncStatus.OK  # Qt writes it now; its own status stays sticky
    assert ini.read_text("utf-8").count("theme=dark") == 1
    store.write("ui/language", "en")
    assert store.sync() is SyncStatus.OK


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")
def test_a_failed_first_save_into_a_missing_file_keeps_failing(folder: Path) -> None:
    folder.chmod(0o555)
    store = QSettingsStore(folder / "s.ini")
    store.write("ui/theme", "dark")
    assert store.sync() is SyncStatus.ACCESS_ERROR
    assert not (folder / "s.ini").exists()


class Stub:
    """A ``QSettings`` with a fixed status and fixed values."""

    def __init__(self, status: QSettings.Status, values: dict[str, object]) -> None:
        self._status = status
        self._values = values

    def sync(self) -> None:
        pass

    def status(self) -> QSettings.Status:
        return self._status

    def allKeys(self) -> list[str]:  # noqa: N802 - the Qt name
        return list(self._values)

    def value(self, name: str) -> object:
        return self._values[name]


def failed_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    values: dict[str, object],
    status: QSettings.Status = QSettings.Status.AccessError,
) -> QSettingsStore:
    store = QSettingsStore(tmp_path / "s.ini")
    monkeypatch.setattr(store, "_qs", Stub(status, values))
    return store


def test_a_missing_file_equals_no_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert failed_store(tmp_path, monkeypatch, {}).sync() is SyncStatus.OK


def test_a_missing_file_does_not_equal_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = failed_store(tmp_path, monkeypatch, {"ui/theme": "dark"})
    assert store.sync() is SyncStatus.ACCESS_ERROR


@pytest.mark.parametrize("status", [QSettings.Status.AccessError, QSettings.Status.FormatError])
def test_a_file_that_holds_the_same_keys_is_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: QSettings.Status
) -> None:
    (tmp_path / "s.ini").write_text('[ui]\ntheme="dark"\n\n[a]\nb\\c=x\n', encoding="utf-8")
    values: dict[str, object] = {"a/b/c": "x", "ui/theme": "dark"}
    assert failed_store(tmp_path, monkeypatch, values, status).sync() is SyncStatus.OK


@pytest.mark.parametrize(
    "values",
    [
        {"ui/theme": "light"},  # another value
        {"ui/theme": "dark", "ui/extra": "x"},  # a key the file lacks
        {},  # a key the memory lacks
        {"ui/theme": ["dark"]},  # not a text
    ],
)
def test_a_file_that_differs_keeps_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, values: dict[str, object]
) -> None:
    (tmp_path / "s.ini").write_text("[ui]\ntheme=dark\n", encoding="utf-8")
    store = failed_store(tmp_path, monkeypatch, values, QSettings.Status.FormatError)
    assert store.sync() is SyncStatus.FORMAT_ERROR


@pytest.mark.parametrize(
    "content",
    [b"[ui]\ntheme=\x00\n", b"[ui]\ntheme=@Variant(x)\n", b"[General]\na=1\n"],
)
def test_a_file_that_is_not_plain_text_keeps_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: bytes
) -> None:
    (tmp_path / "s.ini").write_bytes(content)
    store = failed_store(tmp_path, monkeypatch, {"ui/theme": "dark"})
    assert store.sync() is SyncStatus.ACCESS_ERROR


def test_a_file_that_cannot_be_read_keeps_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "s.ini").mkdir()
    assert failed_store(tmp_path, monkeypatch, {}).sync() is SyncStatus.ACCESS_ERROR
    other = tmp_path / "other"
    other.mkdir()
    (other / "s.ini").write_text("[ui]\ntheme=dark\n", encoding="utf-8")
    (other / "s.ini").chmod(0)
    try:
        if os.geteuid() != 0:
            store = failed_store(other, monkeypatch, {"ui/theme": "dark"})
            assert store.sync() is SyncStatus.ACCESS_ERROR
    finally:
        (other / "s.ini").chmod(0o644)


def test_a_good_status_does_not_read_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "s.ini").write_bytes(b"\x00 not even text")
    store = failed_store(tmp_path, monkeypatch, {"ui/theme": "dark"}, QSettings.Status.NoError)
    assert store.sync() is SyncStatus.OK


def test_creating_a_store_installs_the_pickle_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []
    monkeypatch.setattr(settings_qt, "install_pickle_guard", lambda: calls.append(1))
    store = QSettingsStore(tmp_path / "s.ini")
    assert calls == [1]
    assert store.path == tmp_path / "s.ini"


def test_names_lists_the_keys_the_store_holds(tmp_path: Path) -> None:
    store = QSettingsStore(tmp_path / "s.ini")
    store.write("ui/theme", "dark")
    store.write("a/b/c", "x")
    assert sorted(store.names()) == ["a/b/c", "ui/theme"]
