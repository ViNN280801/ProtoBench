"""Unit tests for the PS 7 / ES 6.5 / UX65-UX69 plot settings model."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any, cast

import pytest
from hypothesis import given
from hypothesis import strategies as st

from protobench.domain.plot_settings import (
    PALETTE_DARK,
    PALETTE_LIGHT,
    CurveSettings,
    PlotSettings,
    PlotSettingsError,
    curve_color,
    display_legend_label,
    merge_overrides,
    nice_step,
    palette_for,
    parse_plot_settings,
    validate_palette,
)


def curve_tree(**overrides: object) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "c0",
        "title": "S",
        "role_title": "",
        "legend_text": "",
        "source_kind": "field",
        "field": "I",
        "expression": "",
        "scale": 1.0,
        "offset": 0.0,
        "axis": "left",
        "unit": "",
        "color": "",
        "color_slot": 0,
        "width": 1.5,
        "style": "solid",
        "marker": "none",
        "marker_size": 6.0,
        "visible": True,
        "smoothing": False,
        "end_label": True,
    }
    base.update(overrides)
    return base


def rich_settings() -> PlotSettings:
    d = PlotSettings(name="absorbance").to_dict()
    d["title_text"] = "Absorbance"
    d["title_visible"] = False
    d["x"]["title"] = "Time"
    d["x"]["unit"] = "s"
    d["x"]["range_mode"] = "follow"
    d["x"]["follow_seconds"] = 45.0
    d["x"]["tick_format"] = "scientific"
    d["left_y"]["title"] = "Signal"
    d["left_y"]["unit"] = "mV"
    d["left_y"]["scale"] = "log"
    d["left_y"]["range_mode"] = "fixed"
    d["left_y"]["min_value"] = 1.0
    d["left_y"]["max_value"] = 1000.0
    d["right_y"]["title"] = "Aux"
    d["second_y_enabled"] = True
    d["second_y_confirmed"] = True
    d["grid"]["major"].update({"visible": True, "color": "#112233", "width": 1.5, "style": "dash"})
    d["grid"]["minor"].update({"visible": True, "spacing": "fixed", "spacing_value": 2.5})
    d["fonts"]["title"].update({"family": "Sans", "size": 16.0, "weight": "bold", "italic": True})
    d["fonts"]["legend"]["size"] = 9.5
    d["legend"].update(
        {"visible": True, "position": "outside_top", "frame": False, "background": True}
    )
    d["export_background"] = "screen"
    d["auto_scroll"] = False
    d["auto_scroll_window_s"] = 20.0
    d["cursor_readout"] = True
    d["pan_enabled"] = False
    d["zoom_enabled"] = True
    d["x_mode"] = "absolute"
    d["template_ref"] = "base-template"
    d["max_points"] = 12345
    d["curves"] = [
        curve_tree(
            id="c_i",
            title="Intensity",
            role_title="Lamp",
            source_kind="field",
            field="I",
            scale=2.0,
            offset=-1.0,
            unit="mV",
            color_slot=2,
            width=2.0,
            style="dot",
            marker="o",
            marker_size=7.0,
        ),
        curve_tree(
            id="c_a",
            title="Absorbance",
            source_kind="expression",
            field="",
            expression="-log10(I / I0)",
            axis="right",
            unit="AU",
            color="#AA00BB",
            width=1.2,
            style="dash_dot",
            marker="s",
            marker_size=5.0,
            visible=False,
            end_label=False,
        ),
    ]
    parsed = parse_plot_settings(d)
    assert parsed.ok, parsed.issues
    return parsed.settings


def test_round_trip_and_defaults() -> None:
    s = rich_settings()
    assert PlotSettings.from_dict(s.to_dict()) == s
    assert PlotSettings.from_tree(s.to_dict()) == s
    assert parse_plot_settings(s.to_dict()).settings.to_dict() == s.to_dict()
    default = PlotSettings()
    assert default.version == 1
    assert default.schema == "protobench.plot-template"
    assert default.export_background == "print"
    assert CurveSettings().smoothing is False


def test_curve_helpers_and_palettes() -> None:
    assert len(PALETTE_LIGHT) == 8 and len(set(PALETTE_LIGHT)) == 8
    assert len(PALETTE_DARK) == 8 and len(set(PALETTE_DARK)) == 8
    assert validate_palette(PALETTE_LIGHT) == ()
    assert validate_palette(list(PALETTE_DARK)) == ()
    assert validate_palette(PALETTE_DARK[:-1]) != ()
    assert validate_palette(["#257de0"] * 8) != ()
    assert validate_palette(["#gg0000"] * 8) != ()
    assert validate_palette("not a palette") != ()
    assert validate_palette(["#257de0"] * 7) != ()
    assert palette_for(False) == PALETTE_LIGHT and palette_for(True) == PALETTE_DARK
    s = rich_settings()
    c0, c1 = s.curves
    assert curve_color(c0, False) == PALETTE_LIGHT[2]
    assert curve_color(c0, True) == PALETTE_DARK[2]
    assert curve_color(c1, False) == "#AA00BB"
    assert display_legend_label(c0) == "Lamp: Intensity"
    assert display_legend_label(c1) == "Absorbance"
    custom_tree = curve_tree(id="c", legend_text="Custom")
    custom = parse_plot_settings(
        {**PlotSettings().to_dict(), "curves": [custom_tree]}
    ).settings.curves[0]
    assert display_legend_label(custom) == "Custom"


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda d: d.update(version=2), "plots.err.version"),
        (lambda d: d.update(schema="other.schema"), "plots.err.version"),
        (lambda d: d.update(extra_field=1), "plots.err.unknown_key"),
        (lambda d: d.pop("grid"), "plots.err.missing_key"),
        (lambda d: d.update(title_visible="yes"), "plots.err.bad_type"),
        (lambda d: d.update(max_points=True), "plots.err.bad_type"),
        (lambda d: d.update(max_points=10), "plots.err.bad_value"),
        (lambda d: d["x"].update(min_value=50.0, max_value=10.0), "plots.err.bad_value"),
        (lambda d: d["x"].update(min_value=float("nan")), "plots.err.bad_number"),
        (lambda d: d["x"].update(min_value=float("inf")), "plots.err.bad_number"),
        (lambda d: d["left_y"].update(scale="polar"), "plots.err.bad_choice"),
        (lambda d: d.update(export_background="png"), "plots.err.bad_choice"),
        (lambda d: d["grid"]["major"].update(color="red"), "plots.err.bad_color"),
        (lambda d: d.update(curves="many"), "plots.err.bad_type"),
        (lambda d: d.update(curves=[{"id": "x"}]), "plots.err.missing_key"),
        (lambda d: d.update(curves=[curve_tree(id="")]), "plots.err.bad_value"),
        (lambda d: d.update(curves=[curve_tree(axis="middle")]), "plots.err.bad_choice"),
        (lambda d: d.update(curves=[curve_tree(color_slot=9)]), "plots.err.bad_value"),
        (lambda d: d.update(curves=[curve_tree(source_kind="magic")]), "plots.err.bad_choice"),
        (lambda d: d.update(curves=[curve_tree(field="bad\nfield")]), "plots.err.bad_value"),
        (
            lambda d: d.update(curves=[curve_tree(id="dup"), curve_tree(id="dup")]),
            "plots.err.bad_value",
        ),
        (
            lambda d: d.update(
                curves=[curve_tree(source_kind="expression", field="", expression="log10(")]
            ),
            "plots.err.expression",
        ),
        (lambda d: d.update(template_ref="x" * 5000), "plots.err.bad_value"),
        (lambda d: d["fonts"]["title"].update(weight="ultra"), "plots.err.bad_choice"),
        (lambda d: d.update(curves=[curve_tree(marker="hexagon")]), "plots.err.bad_choice"),
        (lambda d: d.update(curves=[curve_tree(style="wavy")]), "plots.err.bad_choice"),
        (lambda d: d.update(curves=[curve_tree(width=0.01)]), "plots.err.bad_value"),
        (lambda d: d.update(curves=[curve_tree(marker_size=1000)]), "plots.err.bad_value"),
        (
            lambda d: d.update(curves=[curve_tree(source_kind="field", field="")]),
            "plots.err.bad_value",
        ),
    ],
)
def test_invalid_settings_return_typed_issues(
    mutate: Callable[[dict[str, Any]], None], code: str
) -> None:
    tree = PlotSettings().to_dict()
    tree["curves"] = [curve_tree()]
    mutate(tree)
    result = parse_plot_settings(tree)
    assert not result.ok
    assert code in {i.code for i in result.issues}, result.issues
    assert result.settings == PlotSettings()
    with pytest.raises(PlotSettingsError):
        PlotSettings.from_dict(tree)


def test_parse_never_raises_on_non_dict_and_deep() -> None:
    values: tuple[object, ...] = (None, 42, "str", [1, 2], {"a": {}})
    for bad in values:
        r = parse_plot_settings(bad)
        assert not r.ok and r.settings == PlotSettings()
    deep: dict[str, Any] = {}
    cur = deep
    for _ in range(2000):
        cur["x"] = {}
        cur = cur["x"]
    assert not parse_plot_settings(deep).ok
    with pytest.raises(PlotSettingsError):
        PlotSettings.from_dict(None)


def test_merge_overrides_preserves_untouched_and_validates() -> None:
    tpl = rich_settings()
    over = {
        "title_text": "Changed",
        "grid": {"major": {"color": "#ABCDEF"}},
        "fonts": {"title": {"size": 20.0}},
        "curves": [{"id": "c_a", "marker": "t", "color_slot": 5}],
    }
    res = merge_overrides(tpl, over)
    assert res.ok, res.issues
    merged = res.settings
    assert merged.title_text == "Changed"
    assert merged.grid.major.color == "#ABCDEF"
    assert merged.grid.major.width == tpl.grid.major.width
    assert merged.grid.minor.visible == tpl.grid.minor.visible
    assert merged.fonts.title.size == 20.0 and merged.fonts.title.family == "Sans"
    c_a = next(c for c in merged.curves if c.id == "c_a")
    assert c_a.marker == "t" and c_a.color_slot == 5 and c_a.expression == "-log10(I / I0)"
    assert next(c for c in merged.curves if c.id == "c_i") == tpl.curves[0]
    again = merge_overrides(merged, over)
    assert again.ok and again.settings == merged
    left = merge_overrides(tpl, {"title_text": "L", "grid": {"minor": {"visible": True}}})
    right = merge_overrides(tpl, {"legend": {"visible": False}})
    assert left.ok and right.ok
    assert merge_overrides(left.settings, {"legend": {"visible": False}}).settings == (
        merge_overrides(
            right.settings, {"title_text": "L", "grid": {"minor": {"visible": True}}}
        ).settings
    )
    bad1 = merge_overrides(tpl, {"nope": 1})
    assert not bad1.ok and bad1.settings == tpl
    bad2 = merge_overrides(tpl, {"grid": {"major": {"width": -5}}})
    assert not bad2.ok and bad2.settings == tpl
    bad3 = merge_overrides(tpl, "not a mapping")
    assert not bad3.ok and bad3.settings == tpl
    added = merge_overrides(tpl, {"curves": [curve_tree(id="c_new")]})
    assert added.ok and len(added.settings.curves) == 3


def test_nice_step() -> None:
    assert nice_step(100.0, 10) == 10.0
    assert nice_step(0.0) == 1.0
    assert nice_step(-5.0) == 1.0
    assert nice_step(float("nan")) == 1.0
    assert nice_step(float("inf")) == 1.0
    assert nice_step(0.37, 4) > 0
    for v in (0.001, 0.3, 3.0, 7.2, 999.0):
        assert nice_step(v, 5) > 0 and math.isfinite(nice_step(v, 5))


@st.composite
def settings_strategy(draw: Any) -> Any:
    base = PlotSettings().to_dict()
    base["name"] = draw(st.text(alphabet="abcxyz_- ", min_size=0, max_size=20))
    base["title_text"] = draw(st.text(alphabet="abc 123", min_size=0, max_size=30))
    base["export_background"] = draw(st.sampled_from(["print", "screen"]))
    base["auto_scroll"] = draw(st.booleans())
    base["cursor_readout"] = draw(st.booleans())
    base["second_y_enabled"] = draw(st.booleans())
    base["x"]["follow_seconds"] = draw(
        st.floats(min_value=0.5, max_value=1e6, allow_nan=False, allow_infinity=False)
    )
    base["grid"]["minor"]["visible"] = draw(st.booleans())
    base["grid"]["minor"]["spacing"] = draw(st.sampled_from(["auto", "fixed"]))
    base["grid"]["minor"]["spacing_value"] = draw(
        st.floats(min_value=0.01, max_value=1000, allow_nan=False, allow_infinity=False)
    )
    n = draw(st.integers(min_value=0, max_value=3))
    base["curves"] = []
    for i in range(n):
        c = curve_tree(id=f"curve_{i}")
        c["color_slot"] = draw(st.integers(min_value=0, max_value=7))
        c["axis"] = draw(st.sampled_from(["left", "right"]))
        c["marker"] = draw(st.sampled_from(["none", "o", "s", "d", "t", "x"]))
        base["curves"].append(c)
    return base


@given(settings_strategy())
def test_hypothesis_round_trip_tree(tree: dict[str, Any]) -> None:
    r = parse_plot_settings(tree)
    assert r.ok, r.issues
    assert parse_plot_settings(r.settings.to_dict()).settings == r.settings


@pytest.mark.parametrize("bad", [True, False, 1, 0, 1.5, None, [], {}])
def test_bool_is_not_int(bad: object) -> None:
    t = PlotSettings().to_dict()
    t["auto_scroll"] = cast("Any", bad)
    assert parse_plot_settings(t).ok is isinstance(bad, bool)
