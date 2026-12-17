"""Replacement races between settings validation, Qt reads, and settings saves."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes")


def run_with_watchdog(script: str, path: Path) -> None:
    """Run a real FIFO scenario; fail instead of letting a blocked child hang the suite."""
    try:
        done = subprocess.run(
            [sys.executable, "-c", textwrap.dedent(script), str(path)],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        )
    except subprocess.TimeoutExpired as exc:
        raise AssertionError("settings operation blocked after source replacement") from exc
    assert done.returncode == 0, f"stdout:\n{done.stdout}\nstderr:\n{done.stderr}"


def test_import_replacement_after_validation_is_rejected(tmp_path: Path) -> None:
    run_with_watchdog(
        """
        import errno
        import os
        import stat
        import sys
        from pathlib import Path
        from protobench.infrastructure import profile_ini
        from protobench.infrastructure.profile_ini import IniProfileFile

        path = Path(sys.argv[1])
        path.write_text("[ui]\\ntheme=dark\\n", encoding="utf-8")
        original_is_file = Path.is_file
        original_fstat = profile_ini.os.fstat

        def replace() -> None:
            if not stat.S_ISFIFO(path.stat().st_mode):
                path.unlink()
                os.mkfifo(path)

        def replace_after_path_check(candidate: Path) -> bool:
            found = original_is_file(candidate)
            if candidate == path and found:
                replace()
            return found

        def replace_after_fstat(fd: int) -> os.stat_result:
            found = original_fstat(fd)
            replace()
            return found

        Path.is_file = replace_after_path_check
        profile_ini.os.fstat = replace_after_fstat
        try:
            IniProfileFile().load(path)
        except OSError as exc:
            assert exc.errno in (errno.EINVAL, errno.EBUSY)
        else:
            raise AssertionError("the replacement FIFO was imported")
        """,
        tmp_path / "profile.ini",
    )


def test_direct_qsettings_store_rejects_an_existing_fifo(tmp_path: Path) -> None:
    run_with_watchdog(
        """
        import os
        import sys
        from pathlib import Path
        from protobench.application.ports import SyncStatus
        from protobench.infrastructure.settings_qt import QSettingsStore

        path = Path(sys.argv[1])
        os.mkfifo(path)
        store = QSettingsStore(path)
        assert store.sync() is SyncStatus.ACCESS_ERROR
        """,
        tmp_path / "settings.ini",
    )


def test_direct_qsettings_store_rejects_replacement_after_startup_check(tmp_path: Path) -> None:
    run_with_watchdog(
        """
        import os
        import sys
        from pathlib import Path
        from protobench.application.ports import SyncStatus
        from protobench.infrastructure.profile_ini import check_settings_file
        from protobench.infrastructure.settings_qt import QSettingsStore

        path = Path(sys.argv[1])
        path.write_text("[ui]\\ntheme=dark\\n", encoding="utf-8")
        check = check_settings_file(path, frozenset({"ui/theme"}))
        assert check.unreadable is None
        path.unlink()
        os.mkfifo(path)
        store = QSettingsStore(path)
        assert store.sync() is SyncStatus.ACCESS_ERROR
        """,
        tmp_path / "settings.ini",
    )


def test_startup_survives_replacement_after_check_and_reports_on_sync(tmp_path: Path) -> None:
    run_with_watchdog(
        """
        import os
        import sys
        from pathlib import Path
        from PySide6.QtWidgets import QApplication
        from protobench import app
        from protobench.application.settings import app_keys

        path = Path(sys.argv[1])
        path.write_text("[ui]\\ntheme=dark\\n", encoding="utf-8")
        original = app.check_settings_file

        def replace_after_check(candidate: Path, known: frozenset[str], current: int):
            check = original(candidate, known, current)
            path.unlink()
            os.mkfifo(path)
            return check

        app.check_settings_file = replace_after_check
        application = QApplication([])
        ctx = app.build(application, path)
        assert ctx.settings.get(app_keys.THEME) == "system"
        found = ctx.settings.sync()
        assert found is not None and found.code == "settings.save_failed"
        """,
        tmp_path / "settings.ini",
    )


def test_sync_rejects_a_fifo_swapped_during_qt_sync(tmp_path: Path) -> None:
    run_with_watchdog(
        """
        import os
        import stat
        import sys
        from pathlib import Path
        from PySide6.QtCore import QSettings
        from protobench.application.ports import SyncStatus
        from protobench.infrastructure.settings_qt import QSettingsStore

        path = Path(sys.argv[1])
        path.write_text("[ui]\\ntheme=dark\\n", encoding="utf-8")
        store = QSettingsStore(path)
        store.write("ui/language", "en")
        original = QSettings.sync

        def replace_before_qt_write(settings: QSettings) -> None:
            path.unlink()
            os.mkfifo(path)
            original(settings)

        QSettings.sync = replace_before_qt_write
        assert store.sync() is SyncStatus.ACCESS_ERROR
        assert stat.S_ISFIFO(path.stat().st_mode)
        """,
        tmp_path / "settings.ini",
    )


def test_atomic_rename_replaces_a_final_window_fifo_without_opening_it(tmp_path: Path) -> None:
    run_with_watchdog(
        """
        import os
        import stat
        import sys
        from pathlib import Path
        from protobench.application.ports import SyncStatus
        from protobench.infrastructure import settings_qt
        from protobench.infrastructure.profile_ini import parse_ini
        from protobench.infrastructure.settings_qt import QSettingsStore

        path = Path(sys.argv[1])
        path.write_text("[ui]\\ntheme=dark\\n", encoding="utf-8")
        store = QSettingsStore(path)
        store.write("ui/language", "en")
        original = settings_qt.atomic_write

        def replace_before_atomic_rename(target: Path, data: bytes) -> None:
            path.unlink()
            os.mkfifo(path)
            original(target, data)

        settings_qt.atomic_write = replace_before_atomic_rename
        assert store.sync() is SyncStatus.OK
        assert stat.S_ISREG(path.stat().st_mode)
        assert parse_ini(path.read_bytes()).entries["ui/language"] == "en"
        """,
        tmp_path / "settings.ini",
    )


def test_post_rename_failure_still_rejects_a_fifo_on_retry(tmp_path: Path) -> None:
    run_with_watchdog(
        """
        import os
        import stat
        import sys
        from pathlib import Path
        from protobench.application.ports import SyncStatus
        from protobench.infrastructure import settings_qt
        from protobench.infrastructure.settings_qt import QSettingsStore

        path = Path(sys.argv[1])
        path.write_text("[ui]\\ntheme=dark\\n", encoding="utf-8")
        store = QSettingsStore(path)
        store.write("ui/language", "en")
        original_write = settings_qt.atomic_write
        original_read = settings_qt._read_source
        pending = {"fail": False}

        def write_then_fail(target: Path, data: bytes) -> None:
            original_write(target, data)
            pending["fail"] = True

        def read_with_one_failure(candidate: Path):
            if pending["fail"]:
                pending["fail"] = False
                raise PermissionError(13, "transient post-rename read failure")
            return original_read(candidate)

        settings_qt.atomic_write = write_then_fail
        settings_qt._read_source = read_with_one_failure
        assert store.sync() is SyncStatus.ACCESS_ERROR
        path.unlink()
        os.mkfifo(path)
        assert store.sync() is SyncStatus.ACCESS_ERROR
        assert stat.S_ISFIFO(path.stat().st_mode)
        """,
        tmp_path / "settings.ini",
    )
