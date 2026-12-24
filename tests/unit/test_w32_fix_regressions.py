"""Unit regression tests for W32 review fixes (pure Python, Qt-free)."""

from __future__ import annotations

from dataclasses import replace

from protobench.application.plot_series import (
    PlotSeriesController,
    PlotSeriesHub,
)
from protobench.application.plot_templates import PlotTemplateStore
from protobench.application.settings.app_keys import build_registry
from protobench.application.settings.facade import Settings
from protobench.application.settings.memory_store import MemorySettingsStore
from protobench.domain.plot_settings import (
    CurveSettings,
    PlotSettings,
    smoothed_curve_points,
)


def _curve(cid: str, field: str = "I") -> CurveSettings:
    return CurveSettings(id=cid, title=cid, source_kind="field", field=field)


def _model(curves: list[CurveSettings], max_points: int = 1000) -> PlotSettings:
    tree = PlotSettings(max_points=max_points).to_dict()
    tree["curves"] = [c.to_dict() for c in curves]
    return PlotSettings.from_dict(tree)


def test_source_change_clears_stale_points_but_look_keeps_them() -> None:
    c = PlotSeriesController()
    c.add_series(_curve("c1", "I"))
    c.ingest_fields(1.0, {"I": 1000.0, "T": 21.0})
    c.ingest_fields(2.0, {"I": 1001.0, "T": 22.0})
    assert [y for _, y in c.points("c1")] == [1000.0, 1001.0]

    c.configure_from_settings(_model([_curve("c1", "T")]))
    assert c.points("c1") == ()
    c.ingest_fields(3.0, {"I": 1002.0, "T": 23.0})
    assert c.points("c1") == ((3.0, 23.0),)

    c2 = PlotSeriesController()
    expr_curve = CurveSettings(
        id="e", title="E", source_kind="expression", field="", expression="I * 2"
    )
    c2.add_series(expr_curve)
    c2.ingest_fields(1.0, {"I": 10.0})
    assert c2.points("e") == ((1.0, 20.0),)
    expr_new = CurveSettings(
        id="e", title="E", source_kind="expression", field="", expression="I * 100"
    )
    c2.configure_from_settings(_model([expr_new]))
    assert c2.points("e") == ()
    c2.ingest_fields(2.0, {"I": 10.0})
    assert c2.points("e") == ((2.0, 1000.0),)

    scaled = replace(expr_new, scale=3.0)
    c2.configure_from_settings(_model([scaled]))
    assert c2.points("e") == ()

    # Look-only and axis-only edits keep buffered points.
    c2.ingest_fields(3.0, {"I": 10.0})
    before = c2.points("e")
    look_only = replace(scaled, color_slot=5, width=3.2, axis="right", marker="d")
    c2.configure_from_settings(_model([look_only]))
    assert c2.points("e") == before

    # add_series path also drops stale points on source change.
    c2.add_series(_curve("e", "I"))
    assert c2.points("e") == ()


def test_series_revision_tracks_mutations_monotonically() -> None:
    c = PlotSeriesController()
    c.configure_from_settings(_model([_curve("c1", "I")]))
    r0 = c.series_revision("c1")
    c.ingest_fields(1.0, {"I": 5.0})
    r1 = c.series_revision("c1")
    assert r1 > r0
    c.configure_from_settings(_model([_curve("c1", "T")]))
    assert c.series_revision("c1") != r1


def test_plot_series_hub_isolates_controllers_and_caps() -> None:
    hub = PlotSeriesHub()
    dirty_hits: list[int] = []
    hub.on_change = lambda: dirty_hits.append(1)
    ca = hub.create_controller()
    cb = hub.create_controller()
    ca.configure_from_settings(_model([_curve("c1", "I")], max_points=200))
    cb.configure_from_settings(_model([_curve("c1", "T")], max_points=300))

    hub.ingest_fields(1.0, {"I": 10.0, "T": 777.0})
    assert [y for _, y in ca.points("c1")] == [10.0]
    assert [y for _, y in cb.points("c1")] == [777.0]

    # Value feed by series id goes only to controllers owning that id.
    c_other = hub.create_controller()
    c_other.configure_from_settings(_model([_curve("only_b", "I")], max_points=200))
    hub.ingest_values("only_b", [(float(i), 5.0) for i in range(500)])
    assert len(c_other.points("only_b")) == 200
    assert c_other.points("only_b")[-1] == (499.0, 5.0)
    assert ca.points("c1") == ((1.0, 10.0),)
    assert dirty_hits

    # Removing controller unregisters it from fan-out and drops its buffers.
    hub.remove_controller(ca)
    assert ca not in hub.controllers
    hub.remove_controller(ca)  # idempotent
    hub.clear()
    assert hub.controllers == ()


def test_template_ref_resolution_and_last_used_pointer() -> None:
    raw = MemorySettingsStore()
    settings = Settings(raw, build_registry("en", []))
    store = PlotTemplateStore(settings)
    d = _model([_curve("bc", "I")]).to_dict()
    d["title_text"] = "Template title"
    d["legend"]["visible"] = False
    saved_base = PlotSettings.from_dict(d)
    assert store.save(saved_base, "base-look").ok

    inline = PlotSettings(template_ref="base-look", title_text="Inline override")
    resolved, issues = store.resolve(inline)
    assert issues == ()
    assert resolved.title_text == "Inline override"
    assert resolved.legend.visible is False  # inherited from template
    assert resolved.curves == saved_base.curves  # default curve list did not clobber
    assert resolved.template_ref == "base-look"

    # Unset template_ref returns input unchanged; missing ref falls back with issues.
    same, none_issues = store.resolve(PlotSettings(title_text="Plain"))
    assert same.title_text == "Plain" and none_issues == ()
    missing_res, missing_issues = store.resolve(PlotSettings(template_ref="absent-tpl"))
    assert missing_issues and missing_res.template_ref == "absent-tpl"

    store.mark_last_used("base-look")
    assert store.load_last().ok and store.load_last().settings.title_text == "Template title"
    assert settings.sync() is None


def test_smoothed_curve_points_pure_math() -> None:
    xs, ys = smoothed_curve_points([0.0, 1.0, 2.0, 3.0], [0.0, 10.0, 0.0, 10.0])
    assert len(xs) > 4 and len(xs) == len(ys)
    assert xs[0] == 0.0 and ys[0] == 0.0 and xs[-1] == 3.0 and ys[-1] == 10.0
    assert all(xs[i] < xs[i + 1] for i in range(len(xs) - 1))
    short = smoothed_curve_points([0.0, 1.0], [2.0, 3.0])
    assert short == ([0.0, 1.0], [2.0, 3.0])
    empty = smoothed_curve_points([], [])
    assert empty == ([], [])
