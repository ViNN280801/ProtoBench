"""A59 end to end: the real ``protobench.app.main`` with a payload where Qt would read it.

Each case runs ``main([...])`` in its own process (PySide looks ``pickle.loads`` up once and
keeps it), offscreen, with ``HOME``, ``APPDATA`` and ``XDG_CONFIG_HOME`` in the test folder. The
victim script patches ``QApplication.exec`` to do one thing once the window is up (open the
file dialog, or change the settings file) and to quit. The controls switch the guard and the
private folder off in the victim, or use direct ``QSettings``, to show where the payload fires.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest

from security.a59_native_mutex import native_registry_mutex
from security.test_a59_qt_files import NATIVE_WRITER, _delete_tree, run as run_a59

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

DIRECT_QSETTINGS = textwrap.dedent(
    """
    import sys
    from PySide6.QtCore import QSettings

    settings = QSettings(sys.argv[1], QSettings.Format.IniFormat)
    settings.value("FileDialog/evil")
    """
)

VICTIM = textwrap.dedent(
    """
    import json, os, shutil, sys, threading
    from pathlib import Path
    from PySide6.QtCore import QSettings, QTimer
    from PySide6.QtWidgets import QApplication, QFileDialog
    import protobench.app as appmod
    from protobench.application.settings import app_keys
    from protobench.infrastructure import settings_qt
    from protobench.infrastructure.qt_guard import GUARD
    from protobench.presentation import settings_window
    from protobench.presentation.main_window import MainWindow

    mode, evil, target, marker = sys.argv[1:5]
    watchdog = threading.Timer(60.0, lambda: os._exit(9))  # never hang the test run
    watchdog.daemon = True
    watchdog.start()
    disabled = os.environ.get("PB_DISABLE", "")
    if "guard" in disabled:
        appmod.install_pickle_guard = lambda: None
        settings_qt.install_pickle_guard = lambda: None
    if "folder" in disabled:
        appmod.use_private_qt_folder = lambda folder: []
    report = {}

    def dialog():
        def close_modal():
            w = QApplication.activeModalWidget()
            if w is not None:
                w.reject()
            else:
                QTimer.singleShot(20, close_modal)
        QTimer.singleShot(0, close_modal)
        settings_window.choose_open_path(None, "title", str(Path.home()), "")

    def sidebar():
        urls = []
        def accept_modal():
            w = QApplication.activeModalWidget()
            if isinstance(w, QFileDialog):
                urls.extend(u.toString() for u in w.sidebarUrls())
                w.setDirectory(str(Path(evil).parent))
                w.selectFile(Path(evil).name)
                w.accept()
            elif w is not None:  # a message box: close it, never wait for a click
                w.reject()
            else:
                QTimer.singleShot(20, accept_modal)
        QTimer.singleShot(0, accept_modal)
        settings_window.choose_open_path(None, "title", str(Path.home()), "")
        report["sidebar"] = urls

    def work():
        before = GUARD.refused
        if mode == "dialog-late-registry":
            class Payload:
                def __reduce__(self):
                    return (open, (marker, "w"))

            native = QSettings(
                "HKEY_CURRENT_USER\\\\Software\\\\QtProject\\\\OrganizationDefaults",
                QSettings.Format.NativeFormat,
            )
            native.setValue("FileDialog/history", Payload())
            native.sync()
        elif mode == "dialog-late":  # the file is replaced after the start-up scan
            Path(target).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(evil, target)
        if mode == "sidebar":
            sidebar()
        elif mode.startswith("dialog"):
            dialog()
        else:
            win = next(w for w in QApplication.topLevelWidgets() if isinstance(w, MainWindow))
            settings = win.ctx.settings
            shutil.copyfile(evil, target)
            os.utime(target, (1, 1))  # a time Qt has not seen: it re-reads the file
            settings.set(app_keys.CONFIRM_EXIT, False)
            found = settings.sync()
            report["sync"] = found.code if found is not None else None
            report["theme"] = settings.get(app_keys.THEME)
        report["refused_during"] = GUARD.refused - before

    def after_start():
        try:
            work()
        except Exception as exc:  # a payload that ran leaves Qt without a value to write
            report["error"] = type(exc).__name__
        finally:
            QApplication.instance().exit(0)

    real_exec = QApplication.exec
    def patched_exec(*a):
        QTimer.singleShot(300, after_start)
        return real_exec()
    QApplication.exec = staticmethod(patched_exec)
    args = ["--settings-file", target] if mode == "replace" else []
    report["exit"] = appmod.main(args)
    sys.stdout.write("REPORT " + json.dumps(report) + "\\n")
    """
)


def run(
    script: str, *args: str, home: Path, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    # Isolate the default profile even when a desktop instance is already running.
    env.update(HOME=str(home), APPDATA=str(home / "config"), XDG_CONFIG_HOME=str(home / "config"))
    env.update(extra_env or {})
    return subprocess.run(
        [sys.executable, "-c", script, *args],
        capture_output=True,
        text=True,
        timeout=90,
        env=env,
        check=False,
    )


FILE_DIALOG_REGISTRY = r"Software\QtProject\OrganizationDefaults\FileDialog"
NATIVE_QTPROJECT = "HKEY_CURRENT_USER\\Software\\QtProject\\OrganizationDefaults"


def is_windows() -> bool:
    """Read the platform at call time so both OS branches are checked on every host."""
    return sys.platform == "win32"


@dataclass
class RegistrySnapshot:
    values: dict[str, tuple[object, int]]
    children: dict[str, RegistrySnapshot]


def registry_snapshot(path: str = FILE_DIALOG_REGISTRY) -> RegistrySnapshot | None:
    """Capture every value and child of the native file-dialog key on Windows."""
    snapshot = None
    if sys.platform == "win32":
        import winreg

        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, path)
        except FileNotFoundError:
            return None
        with key:
            values: dict[str, tuple[object, int]] = {}
            for index in range(winreg.QueryInfoKey(key)[1]):
                name, data, kind = winreg.EnumValue(key, index)
                values[name] = (data, kind)
            children: dict[str, RegistrySnapshot] = {}
            for index in range(winreg.QueryInfoKey(key)[0]):
                child = winreg.EnumKey(key, index)
                found = registry_snapshot(f"{path}\\{child}")
                if found is not None:
                    children[child] = found
        snapshot = RegistrySnapshot(values, children)
    return snapshot


def restore_registry(path: str, snapshot: RegistrySnapshot | None) -> None:
    """Restore a registry snapshot without retaining values created by a test."""
    if sys.platform == "win32":
        import winreg

        if snapshot is None:
            _delete_tree(winreg.HKEY_CURRENT_USER, path)
            return
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as key:
            current = [
                winreg.EnumValue(key, index)[0] for index in range(winreg.QueryInfoKey(key)[1])
            ]
            for name in current:
                if name not in snapshot.values:
                    winreg.DeleteValue(key, name)
            for name, (data, kind) in snapshot.values.items():
                winreg.SetValueEx(key, name, 0, kind, cast(Any, data))
            children = [winreg.EnumKey(key, index) for index in range(winreg.QueryInfoKey(key)[0])]
            for child in children:
                if child not in snapshot.children:
                    _delete_tree(winreg.HKEY_CURRENT_USER, f"{path}\\{child}")
        for child, found in snapshot.children.items():
            restore_registry(f"{path}\\{child}", found)


@pytest.fixture(autouse=True)
def restore_file_dialog_registry() -> Iterator[None]:
    """Restore and verify the native file-dialog state around every test in this module."""
    if not is_windows():
        yield
        return
    with native_registry_mutex():
        before = registry_snapshot()
        try:
            yield
        finally:
            restore_registry(FILE_DIALOG_REGISTRY, before)
            assert registry_snapshot() == before, "the file-dialog registry state was not restored"


def file_dialog_value(name: str) -> object:
    """Read one value of the real native file-dialog key."""
    if sys.platform == "win32":
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, FILE_DIALOG_REGISTRY) as key:
            return winreg.QueryValueEx(key, name)[0]
    raise RuntimeError("the registry exists on Windows only")


def write_dialog_payload(marker: Path) -> None:
    """Put the established harmless payload in the history the native dialog reads."""
    done = run_a59(NATIVE_WRITER, NATIVE_QTPROJECT, str(marker), "FileDialog/history")
    assert "STATUS NoError" in done.stdout, done.stderr[-2000:]
    marker.unlink(missing_ok=True)


def assert_refused_at_least_once(report: dict[str, object]) -> None:
    """The native dialog may read its history more than once; every decode must be refused."""
    refused = report["refused_during"]
    assert isinstance(refused, int)
    assert refused >= 1


class Case:
    """One temporary home with a payload file, its marker and the program's folders."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.config = home / "config"
        self.config.mkdir()
        self.marker = home / "PWNED"
        self.evil = home / "evil.conf"
        self.qt = self.config / "ProtoBench" / "qt"
        self.settings = self.config / "ProtoBench" / "ProtoBench.ini"
        done = run(WRITER, str(self.evil), str(self.marker), "FileDialog/evil", home=home)
        assert done.returncode == 0, done.stderr[-2000:]
        assert "@Variant(" in self.evil.read_text(encoding="utf-8", errors="replace")
        self.marker.unlink(missing_ok=True)

    def put_payload(self, where: Path) -> None:
        where.parent.mkdir(parents=True, exist_ok=True)
        where.write_bytes(self.evil.read_bytes())

    def start(
        self,
        mode: str,
        target: Path,
        *,
        disable: str = "",
        fires: bool = False,
        extra_env: dict[str, str] | None = None,
    ) -> dict[str, object]:
        """Run the victim; return its report (empty when ``fires``: a payload that ran)."""
        env = dict(extra_env or {})
        if disable:
            env["PB_DISABLE"] = disable
        done = run(
            VICTIM,
            mode,
            str(self.evil),
            str(target),
            str(self.marker),
            home=self.home,
            extra_env=env,
        )
        if fires:  # a payload that ran leaves Qt with an object it cannot write back
            return {}
        assert done.returncode == 0, done.stderr[-3000:]
        line = next(ln for ln in done.stdout.splitlines() if ln.startswith("REPORT "))
        report: dict[str, object] = json.loads(line.removeprefix("REPORT "))
        assert report["exit"] == 0
        assert "error" not in report
        return report


@pytest.fixture
def case(tmp_path: Path) -> Case:
    return Case(tmp_path)


def test_the_user_qtproject_conf_is_never_read(case: Case) -> None:
    user_file = case.config / "QtProject.conf"
    if is_windows():
        write_dialog_payload(case.marker)
        report = case.start("dialog", user_file)
        assert not case.marker.exists()
        assert_refused_at_least_once(report)
        return
    case.put_payload(user_file)
    report = case.start("dialog", user_file)
    assert not case.marker.exists()
    assert report["refused_during"] == 0  # the payload did not even reach the decoder
    assert user_file.read_bytes() == case.evil.read_bytes()
    assert (case.qt / "QtProject.conf").exists()  # the dialog wrote its state here


@pytest.mark.skipif(
    sys.platform == "win32",
    reason=(
        "the native dialog uses the registry; its payload and the folder scan have separate tests"
    ),
)
@pytest.mark.parametrize("name", ["QtProject.conf", "QtProject.ini"])
def test_a_payload_in_the_private_folder_is_removed_at_start(case: Case, name: str) -> None:
    target = case.qt / name
    case.put_payload(target)
    report = case.start("dialog", target)
    assert not case.marker.exists()
    assert report["refused_during"] == 0
    assert len(list(case.qt.glob(f"{name}.rejected-*"))) == 1
    assert b"@Variant(" not in (case.qt / "QtProject.conf").read_bytes()


def test_a_symlink_in_the_private_folder_is_moved_aside(case: Case) -> None:
    case.qt.mkdir(parents=True)
    link = case.qt / "QtProject.conf"
    try:
        link.symlink_to(case.evil)
    except OSError:
        pytest.skip("symbolic links are not available")
    report = case.start("dialog", link)
    assert not case.marker.exists()
    assert report["refused_during"] == 0
    [moved] = case.qt.glob("QtProject.conf.rejected-*")
    assert moved.is_symlink()
    assert not link.is_symlink()
    assert case.evil.exists()


def test_the_system_scope_file_is_never_read(case: Case) -> None:
    system = case.home / "etc-xdg"
    case.put_payload(system / "QtProject.conf")
    report = case.start(
        "dialog", system / "QtProject.conf", extra_env={"XDG_CONFIG_DIRS": str(system)}
    )
    assert not case.marker.exists()
    assert report["refused_during"] == 0


def test_a_payload_put_in_place_after_the_start_is_refused_by_the_guard(case: Case) -> None:
    if is_windows():
        report = case.start("dialog-late-registry", case.settings)
        assert not case.marker.exists()
        assert_refused_at_least_once(report)
        return
    report = case.start("dialog-late", case.qt / "QtProject.conf")
    assert not case.marker.exists()
    assert report["refused_during"] == 1


def test_a_settings_file_replaced_while_running_conflicts_without_decoding(case: Case) -> None:
    report = case.start("replace", case.settings)
    assert not case.marker.exists()
    assert report["theme"] == "lagoon"
    assert report["sync"] == "settings.save_failed"
    assert report["refused_during"] == 0


def test_control_the_payload_fires_through_main_without_the_guards(case: Case) -> None:
    if is_windows():
        write_dialog_payload(case.marker)
    else:
        case.put_payload(case.config / "QtProject.conf")
    case.start("dialog", case.config / "QtProject.conf", disable="guard,folder", fires=True)
    assert case.marker.exists(), "the file dialog no longer reads its native store: review S1"


def test_control_the_private_folder_alone_keeps_the_payload_out(case: Case) -> None:
    case.put_payload(case.config / "QtProject.conf")
    report = case.start("dialog", case.config / "QtProject.conf", disable="guard")
    assert not case.marker.exists()
    assert report["refused_during"] == 0


def test_control_the_guard_alone_refuses_what_the_folder_would_not_see(case: Case) -> None:
    if is_windows():
        write_dialog_payload(case.marker)
        report = case.start("dialog", case.config / "QtProject.conf", disable="folder")
        assert not case.marker.exists()
        assert_refused_at_least_once(report)
        return
    case.put_payload(case.config / "QtProject.conf")
    report = case.start("dialog", case.config / "QtProject.conf", disable="folder")
    assert not case.marker.exists()
    assert report["refused_during"] == 1


def test_snapshot_blocks_a_replaced_settings_payload_without_the_guard(case: Case) -> None:
    report = case.start("replace", case.settings, disable="guard")
    assert not case.marker.exists()
    assert report["sync"] == "settings.save_failed"
    assert report["refused_during"] == 0


def test_control_direct_qsettings_fires_without_the_guard(case: Case) -> None:
    done = run(DIRECT_QSETTINGS, str(case.evil), home=case.home)
    assert done.returncode == 0, done.stderr[-2000:]
    assert case.marker.exists(), "direct QSettings no longer decodes the harmless marker"


def test_the_file_dialog_keeps_its_sidebar_from_one_start_to_the_next(case: Case) -> None:
    """Qt persists the sidebar in its native store without losing it between starts."""
    first = case.start("sidebar", case.qt / "QtProject.conf")
    sidebar = first["sidebar"]
    assert isinstance(sidebar, list) and len(sidebar) >= 2
    if is_windows():
        visited = str(file_dialog_value("lastVisited"))
        assert case.evil.parent.as_posix() in visited or case.evil.name in visited
        assert file_dialog_value("shortcuts") is not None
    else:
        saved = (case.qt / "QtProject.conf").read_text(encoding="utf-8")
        assert "\nshortcuts=" in saved
    for start in (2, 3):
        again = case.start("sidebar", case.qt / "QtProject.conf")
        assert again["sidebar"] == sidebar, f"start {start}"
    if not is_windows():
        # Only the refused @ByteArray entry made the scan rewrite the file.
        assert all("@ByteArray" in p.read_text("utf-8") for p in case.qt.glob("*.rejected-*"))
