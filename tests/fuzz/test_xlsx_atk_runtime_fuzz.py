"""Pure fuzz properties for plot export snapshot packing (no Qt or network use)."""

from __future__ import annotations

from hypothesis import given, strategies as st

from protobench.application.export_layouts import build_plot_export_source

_LABEL = st.text(alphabet="abcXYZ019-_ ", min_size=0, max_size=12)
_PAIR = st.tuples(
    st.floats(min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False),
    st.floats(min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False),
)


PointsMap = dict[str, list[tuple[float, float]]]
CaseT = tuple[list[tuple[str, str, str]], list[str], PointsMap, str, int]


@st.composite
def _snapshot_inputs(draw: st.DrawFn) -> CaseT:
    sids = draw(
        st.lists(st.text(alphabet="abcXYZ019", min_size=1, max_size=6), max_size=50, unique=True)
    )
    curve_meta = [(sid, draw(_LABEL), draw(_LABEL)) for sid in sids]
    points: PointsMap = {sid: draw(st.lists(_PAIR, min_size=0, max_size=200)) for sid in sids}
    extra_ids: list[str] = []
    n_extra = draw(st.integers(min_value=0, max_value=15))
    for i in range(n_extra):
        extra_sid = f"extra_{i}"
        points[extra_sid] = draw(st.lists(_PAIR, min_size=0, max_size=200))
        extra_ids.append(extra_sid)
    overlap = [sid for sid in sids if draw(st.booleans())]
    missing = draw(
        st.lists(st.text(alphabet="mno", min_size=1, max_size=5), max_size=4, unique=True)
    )
    extra_ids.extend(overlap)
    extra_ids.extend(missing)
    return curve_meta, extra_ids, points, draw(_LABEL), draw(st.integers(0, 100_000))


@given(_snapshot_inputs())
def test_build_plot_export_source_exact_order_totals_and_no_aliasing(
    case: CaseT,
) -> None:
    curve_meta, extra_ids, points, title, dropped = case
    meta_copy = list(curve_meta)
    extras_copy = list(extra_ids)
    points_copy = {k: list(v) for k, v in points.items()}

    source = build_plot_export_source(
        curve_meta,
        extra_ids,
        points,
        title=title,
        dropped_samples=dropped,
    )

    expected_map: dict[str, tuple[tuple[float, float], ...]] = {}
    expected_units: dict[str, str] = {}
    expected_roles: dict[str, str] = {}
    expected_order: list[str] = []
    for sid, unit, role in meta_copy:
        expected_map[sid] = tuple(points_copy.get(sid, ()))
        expected_units[sid] = unit
        expected_roles[sid] = role
        expected_order.append(sid)
    for sid in extras_copy:
        if sid not in expected_map:
            expected_map[sid] = tuple(points_copy.get(sid, ()))
            expected_order.append(sid)

    assert dict(source.series) == expected_map
    assert source.series_order == tuple(expected_order)
    assert source.ordered_ids() == list(dict.fromkeys(expected_order))
    assert dict(source.units) == expected_units
    assert dict(source.roles) == expected_roles
    assert source.title == title
    assert source.dropped_samples == dropped
    assert sum(len(v) for v in source.series.values()) == sum(len(v) for v in expected_map.values())
    for pts in source.series.values():
        assert isinstance(pts, tuple)

    before = dict(source.series)
    for lst in points.values():
        lst.append((999999.0, -999999.0))
        lst.clear()
    meta_copy.clear()
    extra_ids.clear()
    assert dict(source.series) == before
    assert source.series_order == tuple(expected_order)
