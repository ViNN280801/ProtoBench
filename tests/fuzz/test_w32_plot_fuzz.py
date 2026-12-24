"""Hypothesis fuzz tests for plot settings/templates, merge, palette and live series."""

from __future__ import annotations

import json
import math
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from protobench.application.plot_series import PlotSeriesController
from protobench.application.plot_templates import (
    PlotTemplateStore,
    load_template_file,
    parse_template_bytes,
    save_template_file,
)
from protobench.application.series_store import SeriesStore
from protobench.application.settings.app_keys import build_registry
from protobench.application.settings.facade import Settings
from protobench.application.settings.memory_store import MemorySettingsStore
from protobench.domain.plot_settings import (
    CurveSettings,
    PlotSettings,
    curve_color,
    display_legend_label,
    merge_overrides,
    parse_plot_settings,
    validate_palette,
)
from protobench.domain.plot_sources import parse_series_expression

CURVE_FIELDS = dict(CurveSettings().to_dict())


@st.composite
def valid_settings_trees(draw: st.DrawFn) -> dict[str, Any]:
    tree = PlotSettings().to_dict()
    tree["name"] = draw(st.text(alphabet="abcXYZ_ 012", min_size=0, max_size=30))
    tree["title_text"] = draw(st.text(alphabet="abc 012 ()[]", min_size=0, max_size=80))
    tree["title_visible"] = draw(st.booleans())
    tree["auto_scroll"] = draw(st.booleans())
    tree["auto_scroll_window_s"] = draw(
        st.floats(min_value=0.1, max_value=1e6, allow_nan=False, allow_infinity=False)
    )
    tree["export_background"] = draw(st.sampled_from(["print", "screen"]))
    tree["second_y_enabled"] = draw(st.booleans())
    for side in ("x", "left_y", "right_y"):
        tree[side]["scale"] = draw(st.sampled_from(["linear", "log"]))
        tree[side]["range_mode"] = draw(st.sampled_from(["auto", "fixed", "follow"]))
        lo = draw(st.floats(min_value=-1000, max_value=100, allow_nan=False, allow_infinity=False))
        hi = lo + draw(
            st.floats(min_value=0.01, max_value=1000, allow_nan=False, allow_infinity=False)
        )
        tree[side]["min_value"] = lo
        tree[side]["max_value"] = hi
        tree[side]["follow_seconds"] = draw(
            st.floats(min_value=0.1, max_value=10000, allow_nan=False, allow_infinity=False)
        )
    tree["grid"]["major"]["visible"] = draw(st.booleans())
    tree["grid"]["minor"]["visible"] = draw(st.booleans())
    tree["grid"]["minor"]["spacing"] = draw(st.sampled_from(["auto", "fixed"]))
    tree["grid"]["minor"]["spacing_value"] = draw(
        st.floats(min_value=0.01, max_value=1000, allow_nan=False, allow_infinity=False)
    )
    n = draw(st.integers(min_value=0, max_value=5))
    curves = []
    for i in range(n):
        c = dict(CURVE_FIELDS)
        c["id"] = f"id_{i}"
        c["title"] = draw(st.text(alphabet="abcXYZ 12", min_size=0, max_size=20))
        c["role_title"] = draw(st.text(alphabet="abc ", min_size=0, max_size=10))
        c["color_slot"] = draw(st.integers(min_value=0, max_value=7))
        c["axis"] = draw(st.sampled_from(["left", "right"]))
        c["marker"] = draw(st.sampled_from(["none", "o", "s", "d", "t", "x"]))
        c["style"] = draw(st.sampled_from(["solid", "dash", "dot", "dash_dot"]))
        kind = draw(st.sampled_from(["field", "expression"]))
        c["source_kind"] = kind
        c["field"] = f"F{i}" if kind == "field" else ""
        c["expression"] = "-log10(F0 / 2)" if kind == "expression" else ""
        curves.append(c)
    tree["curves"] = curves
    return tree


@given(valid_settings_trees())
def test_valid_tree_roundtrip_and_file_bytes(tree: dict[str, Any]) -> None:
    parsed = parse_plot_settings(tree)
    assert parsed.ok, parsed.issues
    model = parsed.settings
    assert PlotSettings.from_dict(model.to_dict()) == model
    assert parse_plot_settings(model.to_dict()).settings == model
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "t.json"
        assert save_template_file(path, model).ok
        loaded = load_template_file(path)
        assert loaded.ok and loaded.settings == model
        # Overwrite with itself must remain lossless and atomic.
        assert save_template_file(path, model).ok
        assert load_template_file(path).settings == model
    assert display_legend_label(model.curves[0]) if model.curves else True
    for c in model.curves:
        assert curve_color(c, False).startswith("#")


@given(st.binary(min_size=0, max_size=65536))
def test_random_bytes_never_raise_and_default_on_failure(raw: bytes) -> None:
    res = parse_template_bytes(raw)
    if res.ok:
        assert res.issues == () and isinstance(res.settings, PlotSettings)
        assert parse_template_bytes(
            json.dumps(res.settings.to_dict(), ensure_ascii=False).encode("utf-8")
        ).ok
    else:
        assert res.settings == PlotSettings() and res.issues and not res.found


@st.composite
def hostile_mutations(draw: st.DrawFn, base: dict[str, Any]) -> bytes:
    text = json.dumps(base, allow_nan=True)
    mode = draw(st.integers(min_value=0, max_value=9))
    if mode == 0:
        text = text.replace('"auto_scroll": true', '"auto_scroll": NaN', 1)
        text = text.replace('"auto_scroll": false', '"auto_scroll": NaN', 1)
    elif mode == 1:
        text = text[:-1] + ',"version": 1}'  # duplicate key
    elif mode == 2:
        text = text.replace('"version": 1', f'"version": {draw(st.integers(-100, 100))}', 1)
    elif mode == 3:
        depth = draw(st.integers(min_value=1, max_value=300))
        payload = "[" * depth + "]" * depth
        return payload.encode("utf-8")
    elif mode == 4:
        text = '{"curves": [], "x": ' + json.dumps({"min_value": float("inf")}) + "}"
    elif mode == 5:
        bad = draw(
            st.one_of(
                st.none(),
                st.booleans(),
                st.integers(min_value=-(10**30), max_value=10**30),
                st.floats(allow_nan=True, allow_infinity=True),
                st.text(max_size=500),
            )
        )
        base["max_points"] = bad
        text = json.dumps(base, allow_nan=True)
    elif mode == 6:
        base["unknown_key_" + str(draw(st.integers(0, 100)))] = draw(st.integers())
        text = json.dumps(base)
    elif mode == 7:
        return text.encode("utf-8")[: draw(st.integers(0, len(text)))]
    elif mode == 8:
        text = text.replace('"x"', '"x\\u0000"', 1)
    else:
        return text.encode("utf-8") + b"\x00\xff"
    return text.encode("utf-8", errors="replace")


@given(valid_settings_trees(), st.data())
def test_hostile_mutated_json_never_raises_and_falls_back(
    base_tree: dict[str, Any], data: st.DataObject
) -> None:
    raw_bytes = data.draw(hostile_mutations(base_tree))
    res = parse_template_bytes(raw_bytes)
    if not res.ok:
        assert res.settings == PlotSettings() and res.issues


@st.composite
def scalar_leaves(draw: st.DrawFn) -> Any:
    return draw(
        st.one_of(
            st.none(),
            st.booleans(),
            st.integers(min_value=-50, max_value=50),
            st.floats(allow_nan=True, allow_infinity=True),
            st.text(max_size=20),
        )
    )


@given(st.lists(scalar_leaves(), min_size=0, max_size=12))
def test_palette_validation_total_and_exact(items: list[Any]) -> None:
    res = validate_palette(items)
    expected_valid = (
        len(items) == 8
        and all(isinstance(x, str) and len(x) == 7 and x[0] == "#" for x in items)
        and len({x.lower() for x in items if isinstance(x, str)}) == 8
        and all(
            all(ch in "0123456789abcdefABCDEF" for ch in x[1:]) for x in items if isinstance(x, str)
        )
    )
    assert (res == ()) == expected_valid


@given(
    st.tuples(
        st.one_of(
            st.floats(min_value=-100.0, max_value=100.0, allow_nan=False, allow_infinity=False),
            st.just(float("nan")),
            st.just(float("inf")),
            st.just(float("-inf")),
        ),
        st.one_of(
            st.none(),
            st.booleans(),
            st.integers(-50, 50),
            st.floats(allow_nan=True, allow_infinity=True),
            st.text(max_size=6),
        ),
        st.one_of(
            st.none(),
            st.booleans(),
            st.integers(-50, 50),
            st.floats(allow_nan=True, allow_infinity=True),
            st.text(max_size=6),
        ),
    )
)
def test_expression_series_domain_edges_bounded_and_safe(
    sample: tuple[float, object, object],
) -> None:
    c = PlotSeriesController(max_points=8)
    model = CurveSettings(id="s", source_kind="expression", expression="-log10(I / I0)")
    assert c.add_series(model) == ()
    t, i_val, i0 = sample
    fields: dict[str, object] = {}
    if i_val is not None:
        fields["I"] = i_val
    if i0 is not None:
        fields["I0"] = i0
    added = c.ingest_fields(t, fields)
    pts = c.points("s")
    assert len(pts) <= 8
    assert c.per_series_stats("s").count == len(pts)
    if added == 1:
        assert isinstance(i_val, (int, float)) and isinstance(i0, (int, float))
        expected = -math.log10(float(i_val) / float(i0))
        assert math.isclose(list(pts)[-1][1], expected, rel_tol=0, abs_tol=1e-12)
    # Random streaming batches never exceed memory bound and keep non-decreasing t.
    stream = []
    cur_t = 0.0
    for k in range(40):
        cur_t += k % 3 * 0.0  # include repeated timestamps
        stream.append((cur_t, {"I": 0.01 * (k + 1), "I0": 1.0}))
    for t_s, fmap in stream:
        c.ingest_fields(t_s, fmap)
        xs, _ = c.xs_ys("s")
        assert len(xs) <= 8 and all(xs[j] <= xs[j + 1] for j in range(len(xs) - 1))


@given(
    st.integers(min_value=1, max_value=500),
    st.lists(st.integers(min_value=1, max_value=80), min_size=1, max_size=10),
)
def test_store_cursor_pulls_never_duplicate_points(n_points: int, limits: list[int]) -> None:
    store = SeriesStore()
    for i in range(n_points):
        store.append(("run", "I"), i * 1_000_000, float(i))
    c = PlotSeriesController(max_points=max(600, n_points + 10))
    c.add_series(CurveSettings(id="s", source_kind="field", field="I", expression=""))
    pulled_total = 0
    for lim in limits:
        r = c.pull_from_store(store, ("run", "I"), "s", limit=lim)
        pulled_total += r.appended
        assert r.next_cursor >= 0
    # Drain remaining items via repeated small slices.
    while True:
        r = c.pull_from_store(store, ("run", "I"), "s", limit=7)
        pulled_total += r.appended
        if r.appended == 0:
            break
    assert pulled_total == n_points
    pts = c.points("s")
    assert [v for _, v in pts] == [float(i) for i in range(n_points)]
    again = c.pull_from_store(store, ("run", "I"), "s", limit=50)
    assert again.appended == 0


@given(
    st.lists(
        st.tuples(
            st.sampled_from(["save", "load", "delete", "corrupt"]),
            st.sampled_from(["alpha", "beta", "gamma"]),
            st.integers(min_value=0, max_value=20),
        ),
        min_size=1,
        max_size=30,
    )
)
def test_template_store_operations_never_raise_and_corrupt_falls_back(
    ops: list[tuple[str, str, int]],
) -> None:
    raw_store = MemorySettingsStore()
    facade = Settings(raw_store, build_registry("en", []))
    store = PlotTemplateStore(facade, max_templates=3)
    for op, name, tag in ops:
        if op == "save":
            model = PlotSettings.from_dict(
                {**PlotSettings().to_dict(), "title_text": f"Title {tag}"}
            )
            save_res = store.save(model, name)
            assert isinstance(save_res.ok, bool)
            loaded_after = store.load(name)
            assert isinstance(loaded_after.settings, PlotSettings)
        elif op == "load":
            load_res = store.load(name)
            assert isinstance(load_res.settings, PlotSettings)
            if load_res.ok:
                assert not load_res.issues and load_res.settings.name == name
            else:
                assert load_res.settings == PlotSettings() and load_res.issues
        elif op == "delete":
            store.delete(name)
            assert store.load(name).ok is False
        else:
            # Inject garbage directly into memory store slot to simulate bit rot in INI.
            raw_store.write("plots/template_00", "{not json" + str(tag))
            res = store.load(name)
            assert isinstance(res.settings, PlotSettings)
            if not res.ok:
                assert res.settings == PlotSettings() and res.issues
    names = store.names()
    assert len(names) <= 3 and len(set(names)) == len(names)


@given(st.text(alphabet="abcXYZ =-()/0123456789log", min_size=1, max_size=40))
def test_parse_series_expression_fuzz_total(text: str) -> None:
    rhs, issues = parse_series_expression(text)
    assert isinstance(rhs, str)
    if not issues:
        assert rhs and len(rhs) <= len(text)
    else:
        assert rhs == ""
    if issues:
        assert rhs == ""


@given(
    valid_settings_trees(),
    st.dictionaries(
        st.text(alphabet="abc", min_size=1, max_size=6), st.integers(-5, 50), max_size=5
    ),
)
def test_override_commutativity_on_disjoint_keys(
    tree: dict[str, Any], extra: dict[str, int]
) -> None:
    tpl = parse_plot_settings(tree).settings
    del extra
    o1 = {"title_text": "One", "legend": {"visible": False}}
    o2 = {"x": {"title": "XX"}, "grid": {"minor": {"visible": True}}}
    a = merge_overrides(tpl, {**o1, **o2})
    b = merge_overrides(merge_overrides(tpl, o1).settings, o2)
    c = merge_overrides(merge_overrides(tpl, o2).settings, o1)
    assert a.ok and b.ok and c.ok
    assert a.settings == b.settings == c.settings
    again = merge_overrides(a.settings, {**o1, **o2})
    assert again.ok and again.settings == a.settings
    assert isinstance(a.settings, PlotSettings) and isinstance(replace(tpl), PlotSettings)
