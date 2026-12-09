"""A59: what the pickle guard and the private Qt folder do to the process around them.

PySide looks ``pickle.loads`` up once and keeps it, and ``QSettings.setPath`` is process-wide,
so every case runs in its own process and prints one ``REPORT`` line of JSON.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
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
    qs.setValue("ui/theme", Payload())
    qs.sync()
    """
)

GUARD_SCRIPT = textwrap.dedent(
    """
    import json, logging, multiprocessing, pickle, sys
    from pathlib import Path
    from PySide6.QtCore import QSettings
    from protobench.infrastructure.qt_guard import GUARD, install_pickle_guard

    records = []

    class Handler(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    logging.getLogger("protobench").addHandler(Handler())
    real = pickle.loads
    install_pickle_guard()
    install_pickle_guard()
    queue = multiprocessing.Queue()
    queue.put({"a": [1, 2]})
    report = {
        "same_function": pickle.loads is real,
        "round_trip": pickle.loads(pickle.dumps({"k": (1, 2)})) == {"k": (1, 2)},
        "queue": queue.get(timeout=10),
        "after_install": [GUARD.refused, list(records)],
    }
    value = QSettings(sys.argv[1], QSettings.Format.IniFormat).value("ui/theme")
    report["payload_value"] = value
    report["marker"] = Path(sys.argv[2]).exists()
    report["after_payload"] = [GUARD.refused, list(records)]
    report["still_same_function"] = pickle.loads is real
    sys.stdout.write("REPORT " + json.dumps(report) + "\\n")
    """
)

LATE_GUARD = textwrap.dedent(
    """
    import json, pickle, sys
    from PySide6.QtCore import QSettings
    from protobench.infrastructure.qt_guard import PickleGuardError, install_pickle_guard

    real = pickle.loads
    QSettings(sys.argv[1], QSettings.Format.IniFormat).value("ui/theme")  # a real decode
    report = {"marker_before_guard": __import__("pathlib").Path(sys.argv[2]).exists()}
    try:
        install_pickle_guard()
    except PickleGuardError as exc:
        report["error"] = str(exc)
    report["same_function"] = pickle.loads is real
    sys.stdout.write("REPORT " + json.dumps(report) + "\\n")
    """
)

STORE_ONLY = textwrap.dedent(
    """
    import json, pickle, sys
    from pathlib import Path
    from protobench.infrastructure.settings_qt import QSettingsStore

    real = pickle.loads
    store = QSettingsStore(Path(sys.argv[1]))  # no install_pickle_guard() before it
    report = {
        "value": store.read("ui/theme"),
        "marker": Path(sys.argv[2]).exists(),
        "same_function": pickle.loads is real,
    }
    sys.stdout.write("REPORT " + json.dumps(report) + "\\n")
    """
)

BUILD_ONLY = textwrap.dedent(
    """
    import json, shutil, sys
    from pathlib import Path
    from PySide6.QtWidgets import QApplication
    from protobench.app import build
    from protobench.application.settings import app_keys

    app = QApplication(sys.argv[:1])
    ini = Path(sys.argv[1])
    ctx = build(app, ini)  # no install_pickle_guard() and no run()
    shutil.copyfile(sys.argv[3], ini)  # the file changes on disk while running
    ctx.settings.set(app_keys.CONFIRM_EXIT, False)
    ctx.settings.sync()
    report = {"theme": ctx.settings.get(app_keys.THEME), "marker": Path(sys.argv[2]).exists()}
    sys.stdout.write("REPORT " + json.dumps(report) + "\\n")
    """
)

REDIRECT = textwrap.dedent(
    """
    import json, sys
    from pathlib import Path
    from PySide6.QtCore import QSettings
    from protobench.infrastructure.qt_guard import use_private_qt_folder

    folder = Path(sys.argv[1])
    use_private_qt_folder(folder)
    report = {}
    for fmt in (QSettings.Format.NativeFormat, QSettings.Format.IniFormat):
        for scope in (QSettings.Scope.UserScope, QSettings.Scope.SystemScope):
            name = QSettings(fmt, scope, "Org", "App").fileName()
            report[f"{fmt.name}/{scope.name}"] = folder in Path(name).parents
    sys.stdout.write("REPORT " + json.dumps(report) + "\\n")
    """
)


def run(script: str, *args: str, home: Path) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", HOME=str(home))
    env["XDG_CONFIG_HOME"] = str(home / "config")
    env["XDG_CONFIG_DIRS"] = str(home / "etc-xdg")
    return subprocess.run(
        [sys.executable, "-c", script, *args],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=False,
    )


def report(script: str, *args: str, home: Path) -> dict[str, object]:
    done = run(script, *args, home=home)
    assert done.returncode == 0, done.stderr[-2000:]
    line = next(ln for ln in done.stdout.splitlines() if ln.startswith("REPORT "))
    found: dict[str, object] = json.loads(line.removeprefix("REPORT "))
    return found


@pytest.fixture
def payload(tmp_path: Path) -> tuple[Path, Path]:
    """A settings file with a live pickle payload, and the marker it would create."""
    ini = tmp_path / "evil.ini"
    marker = tmp_path / "PWNED"
    done = run(WRITER, str(ini), str(marker), home=tmp_path)
    assert done.returncode == 0, done.stderr[-2000:]
    assert "@Variant(" in ini.read_text(encoding="utf-8", errors="replace")
    marker.unlink(missing_ok=True)
    return ini, marker


def test_the_guard_leaves_pickle_working_and_refuses_a_payload(
    tmp_path: Path, payload: tuple[Path, Path]
) -> None:
    ini, marker = payload
    found = report(GUARD_SCRIPT, str(ini), str(marker), home=tmp_path)
    assert found["same_function"] is True
    assert found["round_trip"] is True
    assert found["queue"] == {"a": [1, 2]}
    assert found["after_install"] == [0, []]  # the self-check is neither counted nor logged
    assert found["payload_value"] is None
    assert found["marker"] is False
    assert found["after_payload"] == [1, ["a pickled settings value was refused"]]
    assert found["still_same_function"] is True


def test_a_guard_installed_after_a_real_decode_fails_closed(
    tmp_path: Path, payload: tuple[Path, Path]
) -> None:
    ini, marker = payload
    found = report(LATE_GUARD, str(ini), str(marker), home=tmp_path)
    assert found["marker_before_guard"] is True  # the decode before the guard ran the payload
    assert found["error"] == "PySide does not use the pickle guard"
    assert found["same_function"] is True  # and the real function is back after the error


def test_a_store_made_without_run_is_guarded(tmp_path: Path, payload: tuple[Path, Path]) -> None:
    ini, marker = payload
    found = report(STORE_ONLY, str(ini), str(marker), home=tmp_path)
    assert found == {"value": None, "marker": False, "same_function": True}


def test_build_without_run_is_guarded(tmp_path: Path, payload: tuple[Path, Path]) -> None:
    evil, marker = payload
    ini = tmp_path / "config" / "ProtoBench" / "ProtoBench.ini"
    found = report(BUILD_ONLY, str(ini), str(marker), str(evil), home=tmp_path)
    assert found == {"theme": "system", "marker": False}


@pytest.mark.skipif(
    sys.platform != "linux", reason="setPath has no effect for NativeFormat on Windows and macOS"
)
def test_the_private_folder_holds_both_formats_and_both_scopes(tmp_path: Path) -> None:
    folder = tmp_path / "private"
    found = report(REDIRECT, str(folder), home=tmp_path)
    assert found == {
        "NativeFormat/UserScope": True,
        "NativeFormat/SystemScope": True,
        "IniFormat/UserScope": True,
        "IniFormat/SystemScope": True,
    }
