"""Adaptive layout tests for plots core (quality gates 4, UX65-UX67)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QSize
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from support import source_pythonpath

from protobench.app import build
from protobench.domain.plot_settings import PlotSettings
from protobench.presentation.areas.plots import PlotsArea
from protobench.presentation.main_window import MIN_SIZE, MainWindow
from qt.layout_probe import clipped_widgets
from qt.test_areas_smoke import assert_translated

pytestmark = pytest.mark.qt

LANGUAGES = ("ru", "en")
THEMES = ("light", "dark")


def _rich_plot_model() -> PlotSettings:
    tree = PlotSettings().to_dict()
    tree["title_text"] = "Photometric response"
    tree["x"]["title"] = "Measurement time"
    tree["x"]["unit"] = "s"
    tree["left_y"]["title"] = "Optical density"
    tree["left_y"]["unit"] = "AU"
    tree["grid"]["minor"]["visible"] = True
    tree["curves"] = []
    for i, marker in enumerate(("o", "s", "t")):
        tree["curves"].append(
            {
                "id": f"curve_{i}",
                "title": f"Channel {i + 1}",
                "role_title": "Detector",
                "legend_text": "",
                "source_kind": "field",
                "field": f"I{i}",
                "expression": "",
                "scale": 1.0,
                "offset": 0.0,
                "axis": "left",
                "unit": "",
                "color": "",
                "color_slot": i * 2,
                "width": 1.6,
                "style": "solid",
                "marker": marker,
                "marker_size": 6.0,
                "visible": True,
                "smoothing": False,
                "end_label": True,
            }
        )
    return PlotSettings.from_dict(tree)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("theme", THEMES)
def test_plots_area_adaptive_sizes_languages_themes_panel_open(
    qtbot: QtBot, tmp_path: Path, language: str, theme: str
) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = build(app, tmp_path / "layout.ini")
    ctx.translator.set_language(language)
    ctx.themes.apply(theme)
    ctx.icons.set_theme(ctx.themes.theme)
    area = PlotsArea(ctx)
    qtbot.addWidget(area)
    area.add_plot_widget(_rich_plot_model())
    area.add_plot_widget(_rich_plot_model())
    area.settings_toggle.setChecked(True)
    area.show()
    try:
        for size in (QSize(480, 320), MIN_SIZE, QSize(1920, 1080)):
            area.resize(size)
            QApplication.processEvents()
            QApplication.processEvents()
            assert area.settings_panel.isVisible()
            assert area.export.isEnabled()
            assert_translated(area, ctx)
            problems = clipped_widgets(area)
            assert problems == [], (language, theme, size, problems)
    finally:
        area.shutdown()
        ctx.translator.set_language("en")
        ctx.themes.apply("light")
        ctx.icons.set_theme(ctx.themes.theme)


def test_plots_tab_inside_main_window_with_plot_and_panel(qtbot: QtBot, tmp_path: Path) -> None:
    from protobench.application.settings.app_keys import CONFIRM_EXIT

    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = build(app, tmp_path / "mw.ini")
    ctx.settings.set(CONFIRM_EXIT, False)
    window: MainWindow | None = None
    tab: Any = None
    try:
        window = MainWindow(ctx)
        qtbot.addWidget(window)
        tab = window.tab_for(window.sessions.sessions[0])
        tab.work.setCurrentWidget(tab.plots)
        ctx.themes.apply("lagoon")
        ctx.icons.set_theme(ctx.themes.theme)
        for language in LANGUAGES:
            ctx.translator.set_language(language)
            tab.plots.retranslate()
            for size in (QSize(1366, 720), MIN_SIZE):
                window.resize(size)
                window.show()
                QApplication.processEvents()
                QApplication.processEvents()
                assert tab.plots.card.isVisible() and tab.plots.action.isVisible()
                assert tab.plots.action.isEnabled()
                problems = clipped_widgets(tab.plots)
                assert problems == [], (language, size, problems)

        tab.plots.add_plot_widget(_rich_plot_model())
        tab.plots.settings_toggle.setChecked(True)
        for language in LANGUAGES:
            for theme in THEMES:
                ctx.translator.set_language(language)
                ctx.themes.apply(theme)
                ctx.icons.set_theme(ctx.themes.theme)
                tab.plots.retranslate()
                for size in (MIN_SIZE, QSize(1920, 1080)):
                    window.resize(size)
                    window.show()
                    QApplication.processEvents()
                    QApplication.processEvents()
                    assert_translated(tab.plots, ctx)
                    assert clipped_widgets(tab.plots) == [], (
                        language,
                        theme,
                        size,
                        clipped_widgets(tab.plots),
                    )
    finally:
        if tab is not None:
            tab.plots.shutdown()
        if window is not None:
            window.shutdown()
            window.close()
        ctx.settings.set(CONFIRM_EXIT, False)
        ctx.translator.set_language("en")
        ctx.themes.apply("light")
        ctx.icons.set_theme(ctx.themes.theme)


SCALE_SCRIPT = textwrap.dedent(
    """
    import json, sys, tempfile
    from pathlib import Path
    from PySide6.QtWidgets import QApplication
    from protobench.app import build
    from protobench.domain.plot_settings import PlotSettings
    from protobench.presentation.areas.plots import PlotsArea
    from qt.layout_probe import clipped_widgets

    app = QApplication(sys.argv[:1])
    with tempfile.TemporaryDirectory() as scratch:
        ctx = build(app, Path(scratch) / "s.ini")
        tree = PlotSettings().to_dict()
        tree["title_text"] = "Scaled plot"
        tree["x"]["title"] = "Time"
        tree["left_y"]["title"] = "Absorbance"
        tree["curves"] = [
            {
                "id": "c1", "title": "A", "role_title": "", "legend_text": "",
                "source_kind": "expression", "field": "", "expression": "-log10(I / I0)",
                "scale": 1.0, "offset": 0.0, "axis": "left", "unit": "", "color": "",
                "color_slot": 1, "width": 1.6, "style": "solid", "marker": "o",
                "marker_size": 6.0, "visible": True, "smoothing": False, "end_label": True,
            }
        ]
        model = PlotSettings.from_dict(tree)
        area = PlotsArea(ctx)
        area.add_plot_widget(model)
        area.settings_toggle.setChecked(True)
        area.show()
        results = []
        for lang in ("ru", "en"):
            for theme in ("light", "dark"):
                ctx.translator.set_language(lang)
                ctx.themes.apply(theme)
                ctx.icons.set_theme(ctx.themes.theme)
                area.retranslate()
                for size in ((480, 320), (960, 600), (1920, 1080)):
                    area.resize(*size)
                    for _ in range(4):
                        app.processEvents()
                    results.append({
                        "lang": lang, "theme": theme, "size": list(size),
                        "clipped": clipped_widgets(area),
                    })
        area.shutdown()
        payload = {"ratio": area.devicePixelRatioF(), "results": results}
        sys.stdout.write("REPORT " + json.dumps(payload) + "\\n")
    """
)


@pytest.mark.parametrize("language", ["ru", "en"])
def test_plots_layout_200_percent_scale(qtbot: QtBot, tmp_path: Path, language: str) -> None:
    script = SCALE_SCRIPT.replace('for lang in ("ru", "en"):', f'for lang in ("{language}",):')
    env = dict(os.environ, QT_SCALE_FACTOR="2", QT_QPA_PLATFORM="offscreen")
    root = Path(__file__).resolve().parents[2]
    env["PYTHONPATH"] = source_pythonpath(root / "tests")
    env.pop("TMPDIR", None)
    done = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=90,
        env=env,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    line = next(ln for ln in done.stdout.splitlines() if ln.startswith("REPORT "))
    report = json.loads(line.removeprefix("REPORT "))
    assert report["ratio"] == 2.0
    failures = [r for r in report["results"] if r["clipped"]]
    assert failures == [], failures
