"""S7 in two real Python processes sharing one settings INI: every S7 facet restored.

Like ``test_restore.py``, the offscreen platform gets a 1920x1080 screen config so its default
800x600 screen cannot clamp restored geometry. Each child builds a fresh ``UiContext`` and
``MainWindow``, paints, exercises real actions, and closes cleanly through ``window.close()``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from protobench.infrastructure.profile_ini import parse_ini

pytestmark = pytest.mark.qt

SCRIPT = textwrap.dedent(
    """
    import base64, json, sys, time
    from pathlib import Path
    from PySide6.QtCore import QRect, Qt
    from PySide6.QtWidgets import QApplication
    from protobench.app import build
    from protobench.application.connection_profiles import ChannelDraft, ConnectionProfile
    from protobench.application.protocol_editor import Draft, Row
    from protobench.application.settings import app_keys as keys
    from protobench.domain.network import TcpSettings
    from protobench.presentation.main_window import MainWindow

    mode, ini_path, work_dir = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])

    def group_action(window, attr, value):
        return next(a for a in getattr(window, attr).actions() if a.data() == value)

    def dump_ctx(ctx, window):
        tab = window.tab_for(window.sessions.sessions[0])
        h = tab.protocol.table.horizontalHeader()
        saved = tab.panel.saved
        geom = window.geometry().getRect()
        return {
            "language": ctx.translator.language,
            "theme": ctx.themes.choice,
            "theme_applied": ctx.themes.theme.id,
            "title_ok": window.windowTitle() == ctx.t("app.name"),
            "geometry": list(geom),
            "dock_area": int(window.dock_host.dockWidgetArea(window.exchange).value),
            "panel_checked": bool(window.actions_["view_connection_panel"].isChecked()),
            "work_index": tab.work.currentIndex(),
            "exchange_page": window.exchange.tabs.currentIndex(),
            "width_2": tab.protocol.table.columnWidth(2),
            "width_3": tab.protocol.table.columnWidth(3),
            "visual_2": h.visualIndex(2),
            "profile_file": saved.path.name if saved is not None else "",
            "session_path": str(tab.protocol.session_path or ""),
        }

    app = QApplication(sys.argv[:1])
    ctx = build(app, ini_path)
    ctx.discovery = None
    ctx.settings.set(keys.CONFIRM_EXIT, False)
    window = MainWindow(ctx)
    window.show()
    deadline = time.monotonic() + 5.0
    while not window._painted and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    tab = window.tab_for(window.sessions.sessions[0])

    if mode == "first":
        proto_path = work_dir / "s7_protocol.json"
        row = Row("commands", "read")
        draft = (
            Draft.new("S7 demo", "0.1.0.0")
            .add(row, "Read")
            .change(row, "code", "21")
            .change(Row(), "protocol.id", "s7_proto")
            .change(Row(), "protocol.version", "2024-05-01")
            .change(Row(), "defaults.layout.blocks", [
                {"id": "start", "kind": "const", "bytes": "02"},
                {"id": "cmd", "kind": "code"},
                {"id": "sum", "kind": "checksum", "algorithm": "XOR",
                 "range": {"from": "cmd", "to": "cmd"}},
                {"id": "end", "kind": "const", "bytes": "03"},
            ])
        )
        ctx.protocol_files().save(draft, proto_path, None)
        tab.protocol.open_path(proto_path)

        profile = ConnectionProfile(
            "Lab S7", ChannelDraft(TcpSettings(host="127.0.0.1", port=15432))
        )
        files = ctx.connection_files
        files.change(files.new_path(), None, profile)
        entries, errors = files.list_profiles()
        entry = entries[0]
        tab.panel.set_profiles(entries)
        tab.panel.apply_draft(entry.profile.channel, entry)

        window.setGeometry(QRect(40, 50, 1000, 640))
        window.dock_host.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, window.exchange)
        window.dock_host.resizeDocks([window.exchange], [260], Qt.Orientation.Horizontal)
        window.actions_["view_connection_panel"].setChecked(False)
        tab.work.setCurrentIndex(min(1, tab.work.count() - 1))
        window.exchange.tabs.setCurrentIndex(1)
        table = tab.protocol.table
        table.setColumnWidth(2, 173)
        table.setColumnWidth(3, 211)
        table.persist()

        group_action(window, "_language_group", "ru").trigger()
        group_action(window, "_theme_group", "ocean").trigger()
        app.processEvents()
        report = dump_ctx(ctx, window)
        report["profile_errors"] = errors
        report["expected_profile_file"] = entry.path.name
        report["expected_proto"] = str(proto_path)
        closed = window.close()
        ctx.settings.sync()
        sys.stdout.write("REPORT " + json.dumps({**report, "closed": closed}) + "\\n")
    else:
        deadline = time.monotonic() + 8.0
        while (
            tab.protocol.pending or tab.protocol.checked is None
        ) and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()
        report = dump_ctx(ctx, window)
        report["pending"] = tab.protocol.pending
        closed = window.close()
        sys.stdout.write("REPORT " + json.dumps({**report, "closed": closed}) + "\\n")
    """
)

CORRUPT_SCRIPT = textwrap.dedent(
    """
    import base64, json, sys
    from pathlib import Path
    from PySide6.QtWidgets import QApplication
    from protobench.app import build
    from protobench.application.settings import app_keys as keys
    from protobench.application.settings.facade import CURRENT_FORMAT, FORMAT_KEY
    from protobench.infrastructure.profile_ini import render_ini
    from protobench.presentation.main_window import MainWindow

    path = Path(sys.argv[1])
    garbage = base64.b64encode(b"\\x00\\xff\\x13not-qt-geometry").decode("ascii")
    path.write_text(render_ini({
        FORMAT_KEY.name: str(CURRENT_FORMAT),
        "ui/language": "en",
        "ui/theme": "light",
        keys.MAIN_GEOMETRY.name: garbage,
        keys.MAIN_STATE.name: garbage,
        "window/current_layout": "not|a|valid|layout",
    }), encoding="utf-8")
    app = QApplication(sys.argv[:1])
    ctx = build(app, path)
    ctx.discovery = None
    ctx.settings.set(keys.CONFIRM_EXIT, False)
    window = MainWindow(ctx)
    window.show()
    app.processEvents()
    rect = list(window.geometry().getRect())
    closed = window.close()
    sys.stdout.write("REPORT " + json.dumps({"rect": rect, "closed": closed}) + "\\n")
    """
)


def _run(mode: str, settings: Path, tmp_path: Path) -> dict[str, object]:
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
    root = Path(__file__).resolve().parents[2]
    src_path = str(root / "src")
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = f"offscreen:configfile={config.name}"
    env["PYTHONPATH"] = src_path + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    script = SCRIPT if mode in ("first", "second") else CORRUPT_SCRIPT
    args = [sys.executable, "-c", script, mode, str(settings.resolve())]
    if script is SCRIPT:
        args.append(str(tmp_path))
    done = subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        cwd=tmp_path,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    line = next(ln for ln in done.stdout.splitlines() if ln.startswith("REPORT "))
    report: dict[str, object] = json.loads(line.removeprefix("REPORT "))
    return report


def test_s7_two_processes_restore_every_item(tmp_path: Path) -> None:
    ini = tmp_path / "config" / "ProtoBench.ini"
    ini.parent.mkdir(parents=True, exist_ok=True)

    first = _run("first", ini, tmp_path)
    assert first["closed"] is True
    assert (first["language"], first["theme"], first["theme_applied"]) == ("ru", "ocean", "ocean")
    assert first["title_ok"] is True
    assert first["geometry"] == [40, 50, 1000, 640]
    assert first["dock_area"] == 2  # Qt.RightDockWidgetArea
    assert first["panel_checked"] is False
    assert (first["work_index"], first["exchange_page"]) == (1, 1)
    assert (first["width_2"], first["width_3"]) == (173, 211)
    assert first["profile_file"] == first["expected_profile_file"]

    stored = parse_ini(ini.read_bytes()).entries
    assert (stored["ui/language"], stored["ui/theme"]) == ("ru", "ocean")
    assert stored["window/main/geometry"] and stored["window/main/state"]
    assert stored["session/profile_ids"] == f'["{first["expected_profile_file"]}"]'
    assert stored["session/protocol_0"] == first["expected_proto"]
    assert stored["protocol/columns"]

    second = _run("second", ini, tmp_path)
    assert second["closed"] is True and second["pending"] is False
    for key in (
        "language",
        "theme",
        "theme_applied",
        "title_ok",
        "geometry",
        "dock_area",
        "panel_checked",
        "work_index",
        "exchange_page",
        "width_2",
        "width_3",
        "visual_2",
        "profile_file",
        "session_path",
    ):
        assert second[key] == first[key], (key, first[key], second[key])
    assert second["session_path"] == first["expected_proto"]


def test_s7_corrupt_geometry_and_layout_fall_back_cleanly(tmp_path: Path) -> None:
    ini = tmp_path / "broken.ini"
    report = _run("corrupt", ini, tmp_path)
    assert report["closed"] is True
    rect = report["rect"]
    assert isinstance(rect, list) and rect[2:] == [1280, 800]
