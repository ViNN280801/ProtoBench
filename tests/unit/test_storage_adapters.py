"""Desktop and standalone writers coordinate on the same destination directory."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from PySide6.QtCore import QLockFile

from protobench.application.connection_profiles import ProfileConflict
from protobench.application.run_journal import RunJournalWriter, atomic_write_bytes
from protobench.application.run_journal_recovery import RecoveryScanner
from protobench.domain.program.journal import JournalHeader
from protobench.infrastructure.connection_files import directory_writer as profile_writer
from protobench.infrastructure.formats.files import Files as DesktopFiles
from protobench.infrastructure.profile_ini import atomic_write
from protobench.infrastructure.run_recording import RunRecording
from protobench_storage import journal, journal_writer, recording, recovery
from protobench_storage.formats import Codec, FormatError
from protobench_storage.formats.files import Files
from protobench_storage.locks import LockConflict, directory_writer


def test_app_reexports_package_types_and_atomic_write() -> None:
    assert JournalHeader is journal.JournalHeader
    assert RunJournalWriter is journal_writer.RunJournalWriter
    assert RecoveryScanner is recovery.RecoveryScanner
    assert RunRecording is recording.RunRecording
    assert atomic_write is atomic_write_bytes


def test_both_document_writers_and_profiles_share_a_lock(tmp_path: Path) -> None:
    codec = Codec(importlib.import_module)
    desktop = DesktopFiles(codec, "1.0.0.0")
    library = Files(codec, "1.0.0.0")
    path = tmp_path / "meter.json"
    doc = codec.validate(
        {
            "format": "protobench.protocol",
            "format_version": 1,
            "app": {"version": "1.0.0.0"},
            "protocol": {"id": "meter", "name": "Meter"},
            "defaults": {"layout": {"blocks": [{"id": "cmd", "kind": "code"}]}},
            "commands": [{"id": "A", "name": "Read", "code": "10", "payload": [], "await": "none"}],
        }
    )
    marker = tmp_path / "backups" / ".protobench-writer.lock"
    with desktop.lock(tmp_path):
        assert marker.is_file()
        with pytest.raises(FormatError) as error:
            library.save(doc, path)
        assert error.value.problem.code == "formats.conflict"
    assert not marker.exists()
    with directory_writer(tmp_path):
        with pytest.raises(FormatError) as error:
            desktop.save(doc, path)
        assert error.value.problem.code == "formats.conflict"
        with pytest.raises(ProfileConflict), profile_writer(tmp_path):
            pytest.fail("profile writer entered a locked directory")
    assert not path.exists()
    assert not list(marker.parent.glob("*.bak"))
    saved = library.save(doc, path)
    assert desktop.read(path) == saved
    assert desktop.save(saved, path) == library.read(path)


def test_direct_qt_lock_is_respected_and_released(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    marker = backups / ".protobench-writer.lock"
    qt = QLockFile(str(marker))
    qt.setStaleLockTime(0)
    assert qt.tryLock(0)
    try:
        with pytest.raises(ProfileConflict), profile_writer(tmp_path):
            pytest.fail("profile writer entered the Qt lock")
        with pytest.raises(LockConflict), directory_writer(tmp_path):
            pytest.fail("standalone writer entered the Qt lock")
        assert qt.isLocked()
    finally:
        qt.unlock()
    with profile_writer(tmp_path):
        assert marker.is_file()
    assert not marker.exists()
