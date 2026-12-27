"""Adaptive layout tests for the experiment tab (quality gates 4, UX61-UX64)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from PySide6.QtCore import QSize
from PySide6.QtWidgets import QApplication, QScrollArea
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.settings.app_keys import CONFIRM_EXIT
from protobench.domain.program.runner import CleanupVerdict
from protobench.presentation.main_window import MIN_SIZE, MainWindow
from qt.layout_probe import clipped_widgets
from qt.test_areas_smoke import assert_translated
from qt.test_w26_program_tab import make_area

pytestmark = pytest.mark.qt

THEMES = ("light", "dark", "lagoon")
LANGUAGES = ("ru", "en")
STATES = ("idle", "run", "hold", "prompt", "cleanup", "problem")


def _populate_state(area: object, state: str) -> None:
    from protobench.presentation.areas.programs import ProgramsArea

    assert isinstance(area, ProgramsArea)
    area.show()
    if state == "run":
        area.start_run()
    elif state == "hold":
        area.hold_panel.update_hold(
            "meter", "s_power", "Timeout waiting for device answer on port", 42.5
        )
    elif state == "prompt":
        area._on_new_prompt(1)
    elif state == "cleanup":
        area.cleanup_panel.show_verdicts(
            {"meter": CleanupVerdict.FAILED, "thermostat": CleanupVerdict.NOT_REACHABLE}
        )
    elif state == "problem":
        area._show_problem(
            area._ctx.t("programs.plural.preflight_errors", count=5)
            + "\n"
            + area._ctx.t("programs.no_steps_reason")
        )


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("theme", THEMES)
def test_program_tab_adaptive_sizes_languages_themes(
    qtbot: QtBot,
    tmp_path: Path,
    state: str,
    language: str,
    theme: str,
) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = build(app, tmp_path / "layout.ini")
    ctx.translator.set_language(language)
    ctx.themes.apply(theme)
    ctx.icons.set_theme(ctx.themes.theme)
    area, *_ = make_area(qtbot, ctx, auto_status=None)
    _populate_state(area, state)
    area.retranslate()
    try:
        for size in (
            QSize(480, 320),
            QSize(MIN_SIZE.width(), MIN_SIZE.height()),
            QSize(1920, 1080),
        ):
            area.resize(size)
            QApplication.processEvents()
            QApplication.processEvents()
            assert area.emergency_button.isVisible()
            assert not area.banners_scroll.isAncestorOf(area.emergency_button)
            assert_translated(area, ctx)
            assert clipped_widgets(area) == [], (
                state,
                language,
                theme,
                size,
                clipped_widgets(area),
            )
    finally:
        ctx.translator.set_language("en")
        ctx.themes.apply("light")
        ctx.icons.set_theme(ctx.themes.theme)


def test_program_tab_inside_main_window_at_min_and_large_size(qtbot: QtBot, tmp_path: Path) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = build(app, tmp_path / "mw_layout.ini")
    ctx.settings.set(CONFIRM_EXIT, False)
    window: MainWindow | None = None
    try:
        for language in LANGUAGES:
            for theme in THEMES:
                ctx.translator.set_language(language)
                ctx.themes.apply(theme)
                ctx.icons.set_theme(ctx.themes.theme)
                if window is None:
                    window = MainWindow(ctx)
                    qtbot.addWidget(window)
                tab = window.tab_for(window.sessions.sessions[0])
                tab.work.setCurrentWidget(tab.programs)
                for size in (QSize(MIN_SIZE.width(), MIN_SIZE.height()), QSize(1920, 1080)):
                    window.resize(size)
                    window.show()
                    window.exchange.restore_panel()
                    QApplication.processEvents()
                    QApplication.processEvents()
                    area = tab.programs
                    assert window.exchange.isVisible()
                    assert_translated(area, ctx)
                    assert area.steps.viewport().height() >= area.fontMetrics().height()
                    bar = area.property_tabs.tabBar()
                    for index in range(bar.count()):
                        assert bar.rect().contains(bar.tabRect(index))
                    for scroll in area.findChildren(QScrollArea):
                        if scroll.isVisible():
                            assert scroll.horizontalScrollBar().maximum() == 0
                    for action in (area.buttons["run"], area.emergency_button, area.add_step):
                        assert action.visibleRegion().contains(action.rect())
                    problems = clipped_widgets(window)
                    assert problems == [], (language, theme, size, problems)
                    area.add_step.click()
                    QApplication.processEvents()
                    viewport = area.steps.viewport()
                    first = area.steps_model.index(0, 1)
                    assert first.isValid()
                    assert viewport.rect().contains(area.steps.visualRect(first))
                    assert clipped_widgets(window) == []
                    assert area.undo_edit()
    finally:
        ctx.settings.set(CONFIRM_EXIT, False)
        if window is not None:
            window.shutdown()
            window.close()
        ctx.translator.set_language("en")
        ctx.themes.apply("light")
        ctx.icons.set_theme(ctx.themes.theme)


SCALE_SCRIPT = textwrap.dedent(
    """
    import importlib, json, sys, tempfile
    from pathlib import Path
    from PySide6.QtWidgets import QApplication
    from protobench.app import build
    from protobench.application.experiment_editor import ExperimentEditor
    from protobench.infrastructure.formats import ExperimentCodec
    from protobench.presentation.areas.programs import ProgramsArea
    from qt.layout_probe import clipped_widgets

    app = QApplication(sys.argv[:1])
    with tempfile.TemporaryDirectory() as scratch:
        ctx = build(app, Path(scratch) / "s.ini")
        ctx.translator.set_language(sys.argv[1])
        ctx.themes.apply("dark")
        ctx.icons.set_theme(ctx.themes.theme)
        codec = ExperimentCodec(importlib.import_module)
        cleanup = {
            "deadline_ms": 3000,
            "steps": [
                {
                    "id": "c1",
                    "kind": "send",
                    "send": {"role": "meter", "command": "lamp_off"},
                }
            ],
        }
        tree = {
            "format": "protobench.experiment",
            "format_version": 1,
            "app": {"version": "0.1.0.0"},
            "id": "scale_prog",
            "name": "Scale program",
            "roles": [
                {
                    "id": "meter",
                    "protocol": {"id": "meter_proto"},
                    "response_timeout_ms": 500,
                    "cleanup": cleanup,
                }
            ],
            "program": [
                {
                    "id": "s1",
                    "kind": "send",
                    "send": {
                        "role": "meter",
                        "command": "lamp_on",
                        "params": {"on": 1},
                    },
                },
                {
                    "id": "lp",
                    "kind": "loop",
                    "count": 600,
                    "period_ms": 1000,
                    "steps": [
                        {
                            "id": "rd",
                            "kind": "send",
                            "send": {
                                "role": "meter",
                                "command": "read",
                                "params": {"wl": 540},
                            },
                        }
                    ],
                },
            ],
        }
        doc = codec.validate(tree)
        editor = ExperimentEditor(doc.experiment, codec=codec)
        area = ProgramsArea(ctx, editor=editor)
        results = []
        for size in ((480, 320), (960, 600), (1920, 1080)):
            area.resize(*size)
            area.show()
            for _ in range(3):
                app.processEvents()
            results.append({"size": list(size), "clipped": clipped_widgets(area)})
        payload = {"ratio": area.devicePixelRatioF(), "results": results}
        sys.stdout.write("REPORT " + json.dumps(payload) + "\\n")
    """
)


@pytest.mark.parametrize("language", LANGUAGES)
def test_program_tab_at_200_percent_scale(language: str) -> None:
    root = Path(__file__).resolve().parents[2]
    tests_dir = str(root / "tests")
    src_dir = str(root / "src")
    env = {
        **os.environ,
        "QT_SCALE_FACTOR": "2",
        "QT_QPA_PLATFORM": "offscreen",
        "PYTHONPATH": os.pathsep.join([tests_dir, src_dir, os.environ.get("PYTHONPATH", "")]),
    }
    result = subprocess.run(
        [sys.executable, "-c", SCALE_SCRIPT, language],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    line = next(ln for ln in result.stdout.splitlines() if ln.startswith("REPORT "))
    report = json.loads(line.removeprefix("REPORT "))
    assert report["ratio"] == 2.0
    for entry in report["results"]:
        assert entry["clipped"] == [], (language, entry)
