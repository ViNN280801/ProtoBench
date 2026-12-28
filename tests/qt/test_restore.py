"""M0 exit criterion: a restart restores the window geometry, the language and the theme.

Two real processes share one settings file. The offscreen platform gets a 1920x1080 screen
(its default 800x600 screen would clamp the restored geometry) and window frame margins, so
the frame and the client area differ as on a desktop: both must come back unchanged.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

from protobench.infrastructure.profile_ini import parse_ini

SCRIPT = textwrap.dedent(
    """
    import json, sys
    from pathlib import Path
    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QApplication
    from protobench.app import build
    from protobench.application.settings import app_keys
    from protobench.presentation.main_window import MainWindow

    mode, path = sys.argv[1], Path(sys.argv[2])
    app = QApplication(sys.argv[:1])
    ctx = build(app, path)
    window = MainWindow(ctx)
    if mode == "maximized":
        ctx.settings.set(app_keys.CONFIRM_EXIT, False)
        window.exchange.restore_panel()
        window.showMaximized()
    else:
        if mode == "desktop":
            window.use_desktop()
        window.show()
    app.processEvents()
    if mode == "first":
        ctx.settings.set(app_keys.CONFIRM_EXIT, False)
        ctx.settings.set(app_keys.language_key("en"), "ru")
        ctx.settings.set(app_keys.THEME, "dark")
        window.setGeometry(QRect(40, 50, 1010, 640))
        app.processEvents()
        window.new_session()
        window.rename_session(window.sessions.sessions[1], "Session 1")
        window.sessions.select(1)
        app.processEvents()
    report = {
        "language": ctx.translator.language,
        "theme": ctx.themes.choice,
        "applied": ctx.themes.theme.id,
        "title": window.windowTitle(),
        "title_key": ctx.t("app.name"),
        "geometry": [window.geometry().getRect()],
        "maximized": window.isMaximized(),
        "exchange": window.exchange.isVisible(),
        "frame": [window.frameGeometry().getRect()],
        "sessions": list(window.sessions.names()),
        "auto_numbers": list(window.sessions.auto_numbers()),
        "current": window.sessions.current_index,
    }
    if mode == "second":
        ctx.translator.set_language("en")
        report["retranslated_sessions"] = list(window.sessions.names())
        report["retranslated_auto_numbers"] = list(window.sessions.auto_numbers())
        report["english_default_name"] = ctx.t("session.default_name", number=1)
    closed = window.close()
    sys.stdout.write("REPORT " + json.dumps({**report, "closed": closed}) + "\\n")
    """
)


def run(mode: str, settings: Path, tmp_path: Path) -> dict[str, object]:
    config = tmp_path / "screen.json"
    config.write_text(
        json.dumps(
            {
                "windowFrameMargins": True,
                "screens": [{"name": "s", "x": 0, "y": 0, "width": 1920, "height": 1080, "dpr": 1}],
            }
        ),
        encoding="utf-8",
    )
    # Qt splits the platform argument at ':', so an absolute Windows path ("C:\...") would
    # end the file name at the drive letter; the child runs in the file's folder instead.
    env = dict(os.environ, QT_QPA_PLATFORM=f"offscreen:configfile={config.name}")
    done = subprocess.run(
        [sys.executable, "-c", SCRIPT, mode, str(settings.resolve())],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        cwd=config.parent,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    line = next(ln for ln in done.stdout.splitlines() if ln.startswith("REPORT "))
    report: dict[str, object] = json.loads(line.removeprefix("REPORT "))
    return report


def test_restart_restores_geometry_language_theme_and_sessions(
    settings_file: Path, tmp_path: Path
) -> None:
    first = run("first", settings_file, tmp_path)
    assert first["closed"] is True
    assert first["auto_numbers"] == [1, None]
    assert (first["language"], first["theme"]) == ("ru", "dark")
    stored = parse_ini(settings_file.read_bytes()).entries
    assert (stored["ui/language"], stored["ui/theme"]) == ("ru", "dark")
    assert stored["window/main/geometry"]

    second = run("second", settings_file, tmp_path)
    assert second["language"] == "ru"
    assert second["theme"] == "dark"
    assert second["applied"] == "dark"
    assert second["title"] == second["title_key"]
    assert second["geometry"] == first["geometry"] == [[40, 50, 1010, 640]]
    assert second["frame"] == first["frame"]
    frame = first["frame"]
    assert isinstance(frame, list) and frame != first["geometry"]
    assert second["sessions"] == first["sessions"]
    assert second["auto_numbers"] == [1, None]
    assert second["retranslated_auto_numbers"] == [1, None]
    before = second["sessions"]
    after = second["retranslated_sessions"]
    assert isinstance(before, list) and isinstance(after, list)
    assert before[1] == after[1] == "Session 1"
    assert before[0] != after[0]
    assert after[0] == second["english_default_name"]
    assert second["current"] == 1


def test_desktop_restores_maximized_window_and_exchange_dock(
    settings_file: Path, tmp_path: Path
) -> None:
    first = run("maximized", settings_file, tmp_path)
    assert first["closed"] and first["maximized"] and first["exchange"]
    for _ in range(2):
        reopened = run("desktop", settings_file, tmp_path)
        assert reopened["maximized"] and reopened["exchange"] and reopened["closed"]
