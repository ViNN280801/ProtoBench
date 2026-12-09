"""A59 beyond the program's own file: Qt's own settings files, a file changed while the
program runs, and a U+FEFF that hides a leading ``@`` from the pre-parser.

Each step runs in its own process: PySide looks ``pickle.loads`` up once and keeps it.

On Windows the tests that open the Qt file dialog write the user's
``HKEY_CURRENT_USER\\Software\\QtProject\\OrganizationDefaults\\FileDialog`` (``lastVisited``,
``history``): Qt cannot move that store. They start at the home folder, so the values stay as
they were. The registry tests write only their own key, ``Software\\ProtoBench-tests``.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

WRITER = textwrap.dedent(
    """
    import sys
    from PySide6.QtCore import QSettings

    class Payload:
        def __reduce__(self):
            return (open, (sys.argv[2], "w"))

    qs = QSettings(sys.argv[1], QSettings.Format.IniFormat)
    qs.setValue(sys.argv[3], Payload())
    qs.sync()
    """
)

FILE_DIALOG = textwrap.dedent(
    """
    import sys
    from pathlib import Path
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    from protobench.infrastructure.qt_guard import install_pickle_guard, use_private_qt_folder
    from protobench.presentation import settings_window

    if "guard" in sys.argv[2]:
        install_pickle_guard()
    if "folder" in sys.argv[2]:
        use_private_qt_folder(Path(sys.argv[1]))
    app = QApplication(sys.argv[:1])

    def close_modal():
        w = QApplication.activeModalWidget()
        if w is not None:
            w.reject()
        else:
            QTimer.singleShot(20, close_modal)

    QTimer.singleShot(0, close_modal)
    settings_window.choose_open_path(None, "title", str(Path.home()), "")
    print("DIALOG CLOSED")
    """
)

RUNTIME_REREAD = textwrap.dedent(
    """
    import shutil, sys
    from pathlib import Path
    from PySide6.QtWidgets import QApplication
    from protobench.app import build
    from protobench.application.settings import app_keys
    from protobench.infrastructure.qt_guard import install_pickle_guard

    install_pickle_guard()
    app = QApplication(sys.argv[:1])
    ctx, splash = build(app, Path(sys.argv[1]))
    splash.close()
    assert ctx.startup_issues == (), ctx.startup_issues
    shutil.copyfile(sys.argv[2], sys.argv[1])  # the file changes on disk while running
    ctx.settings.set(app_keys.CONFIRM_EXIT, False)
    ctx.settings.sync()
    print("THEME", ctx.settings.get(app_keys.THEME))
    """
)

BOM_START = textwrap.dedent(
    """
    import sys
    from pathlib import Path
    from PySide6.QtWidgets import QApplication
    from protobench.app import build
    from protobench.application.settings import app_keys

    app = QApplication(sys.argv[:1])
    ctx, splash = build(app, Path(sys.argv[1]))
    splash.close()
    print("ISSUES", [i.code for i in ctx.startup_issues])
    print("THEME", ctx.settings.get(app_keys.THEME))
    """
)


def run(script: str, *args: str, home: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    if home is not None:
        env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / "config"))
    return subprocess.run(
        [sys.executable, "-c", script, *args],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=False,
    )


def write_payload(ini: Path, marker: Path, key: str) -> None:
    ini.parent.mkdir(parents=True, exist_ok=True)
    done = run(WRITER, str(ini), str(marker), key)
    assert done.returncode == 0, done.stderr[-2000:]
    assert "@Variant(" in ini.read_text(encoding="utf-8", errors="replace")
    marker.unlink(missing_ok=True)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    (tmp_path / "config").mkdir()
    return tmp_path


#: The file dialog reads ``QSettings(UserScope, "QtProject")`` in the native format: an INI
#: file under ``XDG_CONFIG_HOME`` on Linux, the registry on Windows and CFPreferences on
#: macOS, where ``QSettings.setPath`` of the native format has no effect (Qt docs).
qt_project_file = pytest.mark.skipif(
    sys.platform != "linux",
    reason="QtProject.conf and the private Qt folder exist on Linux only (Windows: the "
    "registry, macOS: CFPreferences)",
)


@qt_project_file
def test_qtproject_conf_payload_fires_without_the_guards(home: Path) -> None:
    marker = home / "PWNED"
    write_payload(home / "config" / "QtProject.conf", marker, "FileDialog/evil")
    run(FILE_DIALOG, str(home / "private"), "none", home=home)
    assert marker.exists(), "the file dialog no longer reads QtProject.conf: review S1"


@pytest.mark.skipif(sys.platform == "linux", reason="Linux reads QtProject.conf (tests above)")
def test_qtproject_conf_is_not_read_off_linux(home: Path) -> None:
    """Off Linux the dialog keeps its state elsewhere: a payload in QtProject.conf under
    XDG_CONFIG_HOME does not fire even without the guards (the pickle guard alone covers
    the native store)."""
    marker = home / "PWNED"
    write_payload(home / "config" / "QtProject.conf", marker, "FileDialog/evil")
    done = run(FILE_DIALOG, str(home / "private"), "none", home=home)
    assert "DIALOG CLOSED" in done.stdout, done.stderr[-2000:]
    assert not marker.exists()


@qt_project_file
def test_pickle_guard_stops_a_qtproject_conf_payload(home: Path) -> None:
    """Linux only: elsewhere the dialog never reads QtProject.conf, so the payload cannot fire
    with or without the guard; the registry tests below are the Windows counterpart."""
    marker = home / "PWNED"
    write_payload(home / "config" / "QtProject.conf", marker, "FileDialog/evil")
    done = run(FILE_DIALOG, str(home / "private"), "guard", home=home)
    assert "DIALOG CLOSED" in done.stdout, done.stderr[-2000:]
    assert not marker.exists()


@qt_project_file
def test_private_qt_folder_ignores_the_user_qtproject_conf(home: Path) -> None:
    marker = home / "PWNED"
    write_payload(home / "config" / "QtProject.conf", marker, "FileDialog/evil")
    done = run(FILE_DIALOG, str(home / "private"), "folder", home=home)
    assert "DIALOG CLOSED" in done.stdout, done.stderr[-2000:]
    assert not marker.exists()
    assert (home / "private" / "QtProject.conf").exists()


def test_private_qt_folder_scan_removes_a_payload(home: Path) -> None:
    marker = home / "PWNED"
    private = home / "private"
    write_payload(private / "QtProject.conf", marker, "FileDialog/evil")
    done = run(FILE_DIALOG, str(private), "folder", home=home)
    assert "DIALOG CLOSED" in done.stdout, done.stderr[-2000:]
    assert list(private.glob("QtProject.conf.rejected-*"))
    if sys.platform == "linux":
        # Off Linux the dialog keeps its settings in the native store and never reads the
        # private folder, so there only the scan is checked.
        assert not marker.exists()


def test_pickle_guard_stops_a_payload_read_again_at_run_time(home: Path) -> None:
    marker = home / "PWNED"
    ini = home / "config" / "ProtoBench" / "ProtoBench.ini"
    evil = home / "evil.ini"
    write_payload(evil, marker, "ui/theme")
    done = run(RUNTIME_REREAD, str(ini), str(evil), home=home)
    assert done.returncode == 0, done.stderr[-2000:]
    assert "THEME system" in done.stdout
    assert not marker.exists()


def test_a_bom_before_at_is_refused_at_start(home: Path) -> None:
    ini = home / "config" / "ProtoBench" / "ProtoBench.ini"
    ini.parent.mkdir(parents=True)
    ini.write_bytes(b"\xef\xbb\xbf[ui]\ntheme=\xef\xbb\xbf@ByteArray(dark)\n")
    done = run(BOM_START, str(ini), home=home)
    assert done.returncode == 0, done.stderr[-2000:]
    assert "ISSUES ['settings.startup.reset']" in done.stdout
    assert "THEME system" in done.stdout
    assert not ini.exists() or b"@" not in ini.read_bytes()


LATE_GUARD = textwrap.dedent(
    """
    import sys
    from PySide6.QtCore import QSettings
    from protobench.infrastructure.qt_guard import PickleGuardError, install_pickle_guard

    QSettings(sys.argv[1], QSettings.Format.IniFormat).value("ui/theme")
    try:
        install_pickle_guard()
    except PickleGuardError:
        print("REFUSED")
    """
)


def test_a_guard_installed_too_late_says_so(home: Path) -> None:
    marker = home / "PWNED"
    evil = home / "evil.ini"
    write_payload(evil, marker, "ui/theme")
    done = run(LATE_GUARD, str(evil), home=home)
    assert "REFUSED" in done.stdout, done.stderr[-2000:]


# ----- the native store of Windows ---------------------------------------------------------
#: The tests' own registry key; nothing else of the registry is written (each test uses a
#: key of its own below it).
TEST_KEY = r"Software\ProtoBench-tests"

NATIVE_WRITER = textwrap.dedent(
    """
    import sys
    from PySide6.QtCore import QSettings

    class Payload:
        def __reduce__(self):
            return (open, (sys.argv[2], "w"))

    qs = QSettings(sys.argv[1], QSettings.Format.NativeFormat)
    qs.setValue(sys.argv[3], Payload())
    qs.sync()
    print("STATUS", qs.status().name)
    """
)

NATIVE_READER = textwrap.dedent(
    """
    import sys
    from PySide6.QtCore import QSettings
    from protobench.infrastructure.qt_guard import GUARD, install_pickle_guard

    if sys.argv[3] == "guard":
        install_pickle_guard()
    before = GUARD.refused
    QSettings(sys.argv[1], QSettings.Format.NativeFormat).value(sys.argv[2])
    print("REFUSED", GUARD.refused - before)
    """
)


def _delete_tree(root: int, path: str) -> None:
    """Delete a registry key and every key below it (``DeleteKey`` needs an empty key)."""
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(root, path) as key:
                children = [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]
        except FileNotFoundError:
            return
        for child in children:
            _delete_tree(root, f"{path}\\{child}")
        winreg.DeleteKey(root, path)


@pytest.fixture
def registry_key() -> Iterator[str]:
    """A key of this test alone, ``<TEST_KEY>\\<pid>-<uuid>`` under ``HKEY_CURRENT_USER``, so
    that runs in two worktrees at once never touch each other's payload. Afterwards it is
    deleted, and ``TEST_KEY`` too once no other run has a key in it."""
    if sys.platform != "win32":
        pytest.skip("the registry exists on Windows only")
    else:
        import winreg

        own = f"{TEST_KEY}\\{os.getpid()}-{uuid.uuid4().hex}"
        try:
            yield "HKEY_CURRENT_USER\\" + own
        finally:
            _delete_tree(winreg.HKEY_CURRENT_USER, own)
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, TEST_KEY)
            except OSError:
                pass  # another run still has its key there, or the key is gone already


def write_native_payload(key: str, marker: Path) -> None:
    done = run(NATIVE_WRITER, key, str(marker), "FileDialog/evil")
    assert "STATUS NoError" in done.stdout, done.stderr[-2000:]
    marker.unlink(missing_ok=True)


def test_registry_payload_fires_without_the_guard(registry_key: str, tmp_path: Path) -> None:
    """The control: a ``@Variant`` in the registry runs code when ``QSettings`` reads it, as
    in the file dialog's settings on Windows."""
    marker = tmp_path / "PWNED"
    write_native_payload(registry_key, marker)
    run(NATIVE_READER, registry_key, "FileDialog/evil", "none")
    assert marker.exists(), "QSettings no longer unpickles a registry value: review A59"


def test_pickle_guard_stops_a_registry_payload(registry_key: str, tmp_path: Path) -> None:
    """On Windows the file dialog's settings stay in the registry, out of the private folder:
    the pickle guard alone refuses a payload there."""
    marker = tmp_path / "PWNED"
    write_native_payload(registry_key, marker)
    done = run(NATIVE_READER, registry_key, "FileDialog/evil", "guard")
    assert "REFUSED 1" in done.stdout, done.stderr[-2000:]
    assert not marker.exists()
