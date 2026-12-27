"""S9 A(T) from real T1 runs over TCP and Serial (ES 11.1, 5.5, 6.5, D12, D17)."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from protobench.application.alignment import align, align_row_records
from protobench.domain.alignment import AlignmentConfig, AlignmentMethod, Sample
from protobench.domain.plot_settings import CurveSettings, PlotSettings
from protobench.domain.program.journal import RowRecord
from protobench.presentation.areas.plots import PlotsArea
from protobench.presentation.context import UiContext
from integration.w33_t1_sim import (
    DEFAULT_SETPOINTS,
    MODEL_NOISE_BOUND,
    PHOTOMETER_ID,
    SETTLE_HOLD_MS,
    SETTLE_TOLERANCE_C,
    THERMOSTAT_ID,
    T1RunResult,
    model_absorbance,
    run_t1_experiment,
)

from support import needs_pty

pytestmark = [pytest.mark.integration, needs_pty]


def _val(row: RowRecord, key: str) -> float:
    v = row.values.get(key)
    assert v is not None
    return float(v)


def _assert_pairs_close(
    got: Iterable[tuple[float, float]], expected: Iterable[tuple[float, float]]
) -> None:
    got_list = list(got)
    exp_list = list(expected)
    assert len(got_list) == len(exp_list)
    for g, e in zip(got_list, exp_list, strict=True):
        assert g[0] == pytest.approx(e[0], abs=1e-9)
        assert g[1] == pytest.approx(e[1], abs=1e-9)


@pytest.fixture(scope="module")
def t1_pair(tmp_path_factory: pytest.TempPathFactory) -> tuple[T1RunResult, T1RunResult]:
    root = tmp_path_factory.mktemp("w33_t1_runs")
    r1 = run_t1_experiment(root, "t1run01")
    r2 = run_t1_experiment(root, "t1run02")
    return r1, r2


def _assert_t1_acceptance(r: T1RunResult) -> None:
    assert r.outcome == "completed"
    assert r.state_finished
    assert r.journal_clean
    assert len(r.rows) == 5
    for i, row in enumerate(r.rows):
        t_val = row.values["t_series"]
        a_val = row.values["a_series"]
        assert t_val is not None and a_val is not None
        assert abs(t_val - DEFAULT_SETPOINTS[i]) <= SETTLE_TOLERANCE_C
        assert abs(a_val - model_absorbance(t_val)) <= MODEL_NOISE_BOUND + 0.0005
        assert abs(a_val - model_absorbance(DEFAULT_SETPOINTS[i])) <= 0.006
        assert row.row_id == i + 1
    assert r.verdicts.get(THERMOSTAT_ID) == "done"
    assert r.verdicts.get(PHOTOMETER_ID) == "done"
    assert r.wire_commands["thermostat"].count("set_t") == 5
    assert "off" in r.wire_commands["thermostat"]
    assert "lamp_off" in r.wire_commands["photometer"]
    assert r.wire_commands["photometer"].count("measure") >= 5
    assert r.series_counts["t_series"] >= 5 and r.series_counts["a_series"] >= 5
    assert r.serial_port_path.startswith("/dev/")
    assert r.thermostat_session_id != r.photometer_session_id
    assert SETTLE_HOLD_MS == 60_000


def test_w33_t1_acceptance_and_s9_xy_plot_from_t1_run(
    qtbot: QtBot, ui_ctx: UiContext, t1_pair: tuple[T1RunResult, T1RunResult]
) -> None:
    r1, r2 = t1_pair
    _assert_t1_acceptance(r1)
    _assert_t1_acceptance(r2)

    # Default method rule: rows when X and Y are recorded by one record step.
    auto_cfg = AlignmentConfig(method="auto", same_record_step=True)
    assert auto_cfg.resolve_method() is AlignmentMethod.ROWS
    batch = align_row_records(r1.rows, "t_series", "a_series")
    assert batch.method is AlignmentMethod.ROWS and batch.dropped_count == 0
    expected_pairs = tuple((_val(row, "t_series"), _val(row, "a_series")) for row in r1.rows)
    _assert_pairs_close(batch.xy, expected_pairs)

    role = r1.document.role(PHOTOMETER_ID)
    role_title = role.title if role is not None else PHOTOMETER_ID
    s = PlotSettings(
        title_text="S9 A(T)",
        x_mode="series",
        x_series="t_series",
        alignment_method="auto",
        same_record_step=True,
        auto_scroll=False,
        max_row_skew_ms=60000.0,
        curves=(
            CurveSettings(
                id="a_curve",
                field="a_series",
                source=r1.run_id,
                title="Absorbance",
                role_title=role_title,
                unit="AU",
            ),
        ),
    )
    area = PlotsArea(ui_ctx)
    qtbot.addWidget(area)
    try:
        canvas = area.add_aligned_plot(
            s,
            {
                (r1.run_id, "t_series"): r1.t_samples,
                (r1.run_id, "a_series"): r1.a_samples,
            },
        )
        xs, ys = canvas.curves["a_curve"].getData()
        got_pairs = [(float(x), float(y)) for x, y in zip(xs, ys, strict=True)]
        _assert_pairs_close(got_pairs, expected_pairs)
        _assert_pairs_close(got_pairs, batch.xy)
        assert canvas.dropped_count == 0
        assert canvas.skew_marker_count == 0
        labels = [lab.text for _it, lab in canvas.legend.items]
        assert f"{role_title}: Absorbance" in labels

        # Overlay across two distinct run_ids with 2-tuple SeriesKey (run_id, name).
        overlay = area.render_run_overlay(
            "a_series",
            {
                r1.run_id: {"a_series": r1.a_samples, "t_series": r1.t_samples},
                r2.run_id: {"a_series": r2.a_samples, "t_series": r2.t_samples},
            },
            x_series="t_series",
            method="rows",
            title="Overlay A(T)",
        )
        curves = overlay.settings.curves
        assert len(curves) == 2 and curves[0].id != curves[1].id
        assert curves[0].source == r1.run_id and curves[1].source == r2.run_id
        expected_r1 = tuple((_val(row, "t_series"), _val(row, "a_series")) for row in r1.rows)
        expected_r2 = tuple((_val(row, "t_series"), _val(row, "a_series")) for row in r2.rows)
        for idx, exp in ((0, expected_r1), (1, expected_r2)):
            cxs, cys = overlay.curves[curves[idx].id].getData()
            pts = [(float(x), float(y)) for x, y in zip(cxs, cys, strict=True)]
            assert len(pts) == 5
            _assert_pairs_close(pts, exp)
        leg_labels = [lab.text for _it, lab in overlay.legend.items]
        assert len(leg_labels) == 2 and leg_labels[0] != leg_labels[1]
        assert any(r1.run_id in lbl for lbl in leg_labels)
        assert any(r2.run_id in lbl for lbl in leg_labels)

        evidence = {
            "run1_id": r1.run_id,
            "run2_id": r2.run_id,
            "setpoints_c": list(DEFAULT_SETPOINTS),
            "hold_ms_simulated": SETTLE_HOLD_MS,
            "run1_simulated_run_s": round(r1.simulated_run_s, 3),
            "run1_wall_elapsed_s": round(r1.wall_elapsed_s, 3),
            "run2_simulated_run_s": round(r2.simulated_run_s, 3),
            "run2_wall_elapsed_s": round(r2.wall_elapsed_s, 3),
            "s9_xy_pairs": got_pairs,
            "s9_dropped": canvas.dropped_count,
            "overlay_legend_labels": leg_labels,
            "serial_pty_used": r1.serial_port_path.startswith("/dev/"),
            "thermostat_transport": "TCP",
            "photometer_transport": "Serial",
        }
        out = Path("build/w33_t1_evidence.json")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    finally:
        area.shutdown()


def test_w33_s9_skew_markers_dropped_badge_and_cross_role_linear_xy(
    qtbot: QtBot, ui_ctx: UiContext, t1_pair: tuple[T1RunResult, T1RunResult]
) -> None:
    r1 = t1_pair[0]
    area = PlotsArea(ui_ctx)
    qtbot.addWidget(area)
    try:
        normal = align(r1.t_samples, r1.a_samples, "rows")
        max_normal_skew = max(p.row_skew_ms or 0.0 for p in normal.points)
        limit = max_normal_skew + 50.0
        t_skewed = [
            Sample(s.t + (limit + 5000.0 if i in (0, 3) else 0.0), s.value, s.row_id)
            for i, s in enumerate(r1.t_samples)
        ]
        s_skew = PlotSettings(
            x_mode="series",
            x_series="t_series",
            alignment_method="rows",
            max_row_skew_ms=limit,
            show_skew_markers=True,
            show_dropped_count=True,
            auto_scroll=False,
            curves=(CurveSettings(id="a_c", field="a_series", title="Absorbance"),),
        )
        c_skew = area.add_aligned_plot(s_skew, {"t_series": t_skewed, "a_series": r1.a_samples})
        xs, ys = c_skew.curves["a_c"].getData()
        assert len(list(xs)) == 5 and len(list(ys)) == 5
        assert c_skew.skew_marker_count == 2
        assert c_skew.skew_marker_count > 0
        assert c_skew.dropped_count == 0
        assert c_skew.skew_markers not in c_skew.vb.addedItems
        y_lo, y_hi = c_skew.vb.viewRange()[1]
        a_vals = [_val(row, "a_series") for row in r1.rows]
        assert (
            y_lo < min(a_vals)
            and y_hi > max(a_vals)
            and (y_hi - y_lo) < (max(a_vals) - min(a_vals)) * 2.0
        )

        # Linear with tiny max_gap_ms drops base samples and shows dropped count on plot.
        s_gap = PlotSettings(
            x_mode="series",
            x_series="t_series",
            alignment_method="linear",
            max_gap_ms=0.5,
            show_dropped_count=True,
            auto_scroll=False,
            curves=(CurveSettings(id="a_g", field="a_series", title="Absorbance"),),
        )
        c_gap = area.add_aligned_plot(s_gap, {"t_series": r1.t_samples, "a_series": r1.a_samples})
        assert c_gap.dropped_count > 0
        assert not c_gap.dropped_label.isHidden()
        assert str(c_gap.dropped_count) in c_gap.dropped_label.text()

        # Cross-role X-Y linear: base Y is photometer A series, X is thermostat T series with
        # different sample timestamps -> T brought to A times gives (x_out[j], y_j).
        t_cross = [
            Sample(0.0, 20.0),
            Sample(1000.0, 30.0),
            Sample(2000.0, 40.0),
            Sample(3000.0, 50.0),
        ]
        a_cross = [Sample(250.0, 0.42), Sample(1250.0, 0.55), Sample(2250.0, 0.68)]
        expected = align(t_cross, a_cross, "linear", max_gap_ms=5000.0).xy
        _assert_pairs_close(expected, ((22.5, 0.42), (32.5, 0.55), (42.5, 0.68)))
        s_lin = PlotSettings(
            x_mode="series",
            x_series="t_cross",
            alignment_method="linear",
            max_gap_ms=5000.0,
            auto_scroll=False,
            curves=(CurveSettings(id="lin_c", field="a_cross", title="A vs T"),),
        )
        c_lin = area.add_aligned_plot(s_lin, {"t_cross": t_cross, "a_cross": a_cross})
        lxs, lys = c_lin.curves["lin_c"].getData()
        got = [(float(x), float(y)) for x, y in zip(lxs, lys, strict=True)]
        _assert_pairs_close(got, expected)
        assert c_lin.dropped_count == 0
    finally:
        area.shutdown()
