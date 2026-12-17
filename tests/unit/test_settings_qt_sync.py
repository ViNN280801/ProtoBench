"""``QSettingsStore.sync`` after a failed save: the file decides, not the sticky status."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings
from support import needs_read_denial, needs_symlinks, needs_write_denial

from protobench.application.ports import SyncStatus
from protobench.application.settings import app_keys
from protobench.application.settings.facade import Settings
from protobench.infrastructure import settings_qt
from protobench.infrastructure.profile_ini import FileSnapshot, atomic_write, parse_ini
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


@needs_write_denial
def test_a_sticky_access_error_stops_once_the_file_is_written(folder: Path) -> None:
    ini = folder / "s.ini"
    store = QSettingsStore(ini)
    store.write("ui/theme", "light")
    assert store.sync() is SyncStatus.OK
    ini.chmod(0o444)
    if os.name == "posix":
        folder.chmod(0o555)
    store.write("ui/theme", "dark")
    assert store.sync() is SyncStatus.ACCESS_ERROR
    assert store.sync() is SyncStatus.ACCESS_ERROR  # still not on disk
    ini.chmod(0o644)
    folder.chmod(0o755)
    assert store.sync() is SyncStatus.OK  # Qt writes it now; its own status stays sticky
    assert ini.read_text("utf-8").count("theme=dark") == 1
    store.write("ui/language", "en")
    assert store.sync() is SyncStatus.OK


@needs_write_denial
def test_a_failed_first_save_into_a_missing_file_keeps_failing(folder: Path) -> None:
    if os.name == "posix":
        folder.chmod(0o555)
        ini = folder / "s.ini"
    else:
        blocker = folder / "not-a-folder"
        blocker.write_text("x", encoding="utf-8")
        ini = blocker / "s.ini"
    store = QSettingsStore(ini)
    store.write("ui/theme", "dark")
    assert store.sync() is SyncStatus.ACCESS_ERROR
    assert not ini.exists()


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


def test_a_directory_cannot_be_read_as_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "s.ini").mkdir()
    assert failed_store(tmp_path, monkeypatch, {}).sync() is SyncStatus.ACCESS_ERROR


@needs_read_denial
def test_an_unreadable_file_keeps_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ini = tmp_path / "s.ini"
    ini.write_text("[ui]\ntheme=dark\n", encoding="utf-8")
    ini.chmod(0)
    try:
        store = failed_store(tmp_path, monkeypatch, {"ui/theme": "dark"})
        assert store.sync() is SyncStatus.ACCESS_ERROR
    finally:
        ini.chmod(0o644)


def test_a_good_status_still_validates_the_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "s.ini").write_bytes(b"\x00 not even text")
    store = failed_store(tmp_path, monkeypatch, {"ui/theme": "dark"}, QSettings.Status.NoError)
    assert store.sync() is SyncStatus.ACCESS_ERROR


def fail_once_after_rename(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail only the source verification immediately after a successful atomic rename."""
    original_write = atomic_write
    original_read = settings_qt._read_source
    pending = {"armed": True, "fail": False}

    def write_then_fail(path: Path, data: bytes) -> None:
        original_write(path, data)
        if pending["armed"]:
            pending["armed"] = False
            pending["fail"] = True

    def read_with_one_failure(path: Path) -> FileSnapshot | None:
        if pending["fail"]:
            pending["fail"] = False
            raise PermissionError(13, "transient post-rename read failure")
        return original_read(path)

    monkeypatch.setattr(settings_qt, "atomic_write", write_then_fail)
    monkeypatch.setattr(settings_qt, "_read_source", read_with_one_failure)


def test_one_shot_post_rename_read_failure_recovers_and_saves_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ini = tmp_path / "s.ini"
    ini.write_text("[ui]\ntheme=dark\n", encoding="utf-8")
    store = QSettingsStore(ini)
    store.write("ui/language", "en")
    fail_once_after_rename(monkeypatch)

    assert store.sync() is SyncStatus.ACCESS_ERROR
    assert parse_ini(ini.read_bytes()).entries == {"ui/theme": "dark", "ui/language": "en"}
    assert store.sync() is SyncStatus.OK

    store.write("ui/theme", "nord")
    assert store.sync() is SyncStatus.OK

    restarted = QSettingsStore(ini)
    assert restarted.read("ui/theme") == "nord"
    assert restarted.read("ui/language") == "en"


def test_an_edit_before_retry_is_saved_instead_of_the_attempted_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ini = tmp_path / "s.ini"
    ini.write_text("[ui]\ntheme=system\n", encoding="utf-8")
    store = QSettingsStore(ini)
    store.write("ui/theme", "dark")
    fail_once_after_rename(monkeypatch)
    assert store.sync() is SyncStatus.ACCESS_ERROR
    assert parse_ini(ini.read_bytes()).entries == {"ui/theme": "dark"}

    store.write("ui/theme", "light")
    assert store.sync() is SyncStatus.OK

    restarted = QSettingsStore(ini)
    assert restarted.read("ui/theme") == "light"


def test_post_rename_failure_does_not_accept_external_mismatched_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ini = tmp_path / "s.ini"
    ini.write_text("[ui]\ntheme=dark\n", encoding="utf-8")
    store = QSettingsStore(ini)
    store.write("ui/language", "en")
    fail_once_after_rename(monkeypatch)
    assert store.sync() is SyncStatus.ACCESS_ERROR
    ini.write_text("[ui]\ntheme=light\n", encoding="utf-8")

    assert store.sync() is SyncStatus.ACCESS_ERROR

    assert parse_ini(ini.read_bytes()).entries == {"ui/theme": "light"}


@needs_symlinks
def test_post_rename_failure_does_not_accept_the_same_bytes_on_another_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = tmp_path / "real.ini"
    real.write_text("[ui]\ntheme=dark\n", encoding="utf-8")
    other = tmp_path / "other.ini"
    link = tmp_path / "link.ini"
    link.symlink_to(real)
    store = QSettingsStore(link)
    store.write("ui/language", "en")
    fail_once_after_rename(monkeypatch)
    assert store.sync() is SyncStatus.ACCESS_ERROR
    other.write_bytes(real.read_bytes())
    link.unlink()
    link.symlink_to(other)

    assert store.sync() is SyncStatus.ACCESS_ERROR

    assert link.resolve() == other
    assert parse_ini(other.read_bytes()).entries == {"ui/theme": "dark", "ui/language": "en"}


def test_external_modification_conflicts_without_overwriting_the_source(tmp_path: Path) -> None:
    ini = tmp_path / "s.ini"
    ini.write_text("[ui]\ntheme=light\n", encoding="utf-8")
    store = QSettingsStore(ini)
    settings = Settings(store, app_keys.build_registry("en", []))
    settings.set(app_keys.THEME, "nord")
    ini.write_text("[ui]\ntheme=dark\n", encoding="utf-8")

    found = settings.sync()

    assert found is not None and found.code == "settings.save_failed"
    assert parse_ini(ini.read_bytes()).entries == {"ui/theme": "dark"}


def test_replacing_the_source_with_identical_content_is_a_conflict(tmp_path: Path) -> None:
    ini = tmp_path / "s.ini"
    ini.write_text("[ui]\ntheme=dark\n", encoding="utf-8")
    store = QSettingsStore(ini)
    store.write("ui/language", "en")
    replacement = tmp_path / "replacement.ini"
    replacement.write_bytes(ini.read_bytes())
    replacement.replace(ini)

    assert store.sync() is SyncStatus.ACCESS_ERROR
    assert "language" not in ini.read_text(encoding="utf-8")


def test_qsettings_receives_only_a_private_regular_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ini = tmp_path / "s.ini"
    ini.write_text("[ui]\ntheme=dark\n", encoding="utf-8")
    paths: list[str] = []

    class RecordingQSettings(QSettings):
        def __init__(self, path: str, format: QSettings.Format) -> None:
            paths.append(path)
            super().__init__(path, format)

    monkeypatch.setattr(settings_qt, "QSettings", RecordingQSettings)
    store = QSettingsStore(ini)

    assert store.read("ui/theme") == "dark"
    assert paths != [str(ini)]
    assert Path(paths[0]).is_file()
    assert Path(paths[0]).parent != ini.parent


@needs_symlinks
def test_sync_through_a_symlink_preserves_the_link_and_updates_its_target(
    tmp_path: Path,
) -> None:
    real = tmp_path / "real.ini"
    real.write_text("[ui]\ntheme=dark\n", encoding="utf-8")
    link = tmp_path / "link.ini"
    link.symlink_to(real)
    store = QSettingsStore(link)
    store.write("ui/theme", "nord")

    assert store.sync() is SyncStatus.OK

    assert link.is_symlink()
    assert parse_ini(real.read_bytes()).entries == {"ui/theme": "nord"}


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


def test_refresh_re_reads_the_validated_source_and_preserves_later_conflict_checks(
    tmp_path: Path,
) -> None:
    ini = tmp_path / "s.ini"
    first = QSettingsStore(ini)
    second = QSettingsStore(ini)
    first.write("ui/theme", "dark")
    assert first.sync() is SyncStatus.OK
    assert second.read("ui/theme") is None

    first.write("ui/theme", "nord")
    assert first.sync() is SyncStatus.OK
    assert second.refresh() is SyncStatus.OK
    assert second.read("ui/theme") == "nord"
    second.write("ui/language", "en")
    assert second.sync() is SyncStatus.OK

    assert first.refresh() is SyncStatus.OK
    first.write("ui/theme", "light")
    assert first.sync() is SyncStatus.OK
    second.write("ui/language", "ru")
    assert second.sync() is SyncStatus.ACCESS_ERROR
    assert parse_ini(ini.read_bytes()).entries["ui/language"] == "en"


def test_refresh_preserves_unsaved_local_values_and_reports_same_key_conflicts(
    tmp_path: Path,
) -> None:
    ini = tmp_path / "s.ini"
    first = QSettingsStore(ini)
    second = QSettingsStore(ini)
    second.write("session/names", '["Dirty"]')
    first.write("ui/theme", "dark")
    assert first.sync() is SyncStatus.OK

    assert second.refresh() is SyncStatus.OK
    assert second.read("session/names") == '["Dirty"]'
    assert second.read("ui/theme") == "dark"
    assert second.sync() is SyncStatus.OK

    assert first.refresh() is SyncStatus.OK
    second.write("ui/language", "ru")
    first.write("ui/language", "en")
    assert first.sync() is SyncStatus.OK
    assert second.refresh() is SyncStatus.OK
    assert second.read("ui/language") == "ru"
    assert second.sync() is SyncStatus.ACCESS_ERROR
    second.write("ui/language", "en")
    assert second.sync() is SyncStatus.OK


def test_refresh_refuses_an_invalid_source_without_replacing_the_private_snapshot(
    tmp_path: Path,
) -> None:
    ini = tmp_path / "s.ini"
    ini.write_text("[ui]\ntheme=dark\n", encoding="utf-8")
    store = QSettingsStore(ini)
    ini.write_text("[ui]\ntheme=@Variant(payload)\n", encoding="utf-8")

    assert store.refresh() is SyncStatus.ACCESS_ERROR
    assert store.read("ui/theme") == "dark"
    assert parse_ini(ini.read_bytes()).refused
