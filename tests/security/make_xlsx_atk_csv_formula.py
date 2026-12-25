"""Input builders for ATK-xlsx-export CSV formula injection findings (no binary blobs)."""

from __future__ import annotations

from pathlib import Path

from integration.w34_run_fixtures import FakeClock, make_header
from protobench.application.export_common import ExportOptions
from protobench.application.export_layouts import PlotSeriesSource
from protobench.application.export_xlsx import export_plot_data, export_run_data
from protobench.application.run_journal import RunJournalWriter
from protobench.domain.program.journal import SeriesMeta

NUL_FORMULA_SERIES = "\x00=7*6"
NUL_FORMULA_UNIT = "\x00=40+2"
HEADER_FORMULA_SERIES = "=7*6"


def build_nul_plot_source() -> PlotSeriesSource:
    return PlotSeriesSource(
        series={NUL_FORMULA_SERIES: ((0.0, 1.5), (1.0, 2.5))},
        units={NUL_FORMULA_SERIES: NUL_FORMULA_UNIT},
        roles={NUL_FORMULA_SERIES: "det_role"},
        series_order=(NUL_FORMULA_SERIES,),
        title="nul_plot",
    )


def build_hostile_series_run(
    data_root: Path,
    run_id: str,
    series_id: str,
    unit: str = "AU",
    step_id: str = "step1",
) -> Path:
    clock = FakeClock()
    header = make_header(run_id, clock.ns, series=(SeriesMeta(series_id, "Title", unit),))
    writer = RunJournalWriter.create(
        data_root,
        header=header,
        clock=clock,
        wall_clock_ns=lambda: 1_700_000_000_000_000_000,
    )
    for i in range(3):
        clock.ns += 10_000_000
        writer.record_row(
            values={series_id: 1.5 + i},
            value_times_ns={series_id: clock.ns},
            t_mono_ns=clock.ns,
            step_id=step_id,
            row_id=i + 1,
        )
    for i in range(3):
        clock.ns += 5_000_000
        writer.record_sample(
            (run_id, series_id),
            clock.ns,
            2.5 + i,
            unit=unit,
            role="role_a",
            row_id=i + 1,
            step_id=step_id,
            t_tx_ns=clock.ns - 1_000_000,
            t_rx_ns=clock.ns,
        )
    writer.flush_now(timeout_s=5.0)
    writer.finish("completed", verdicts={}, timeout_s=5.0)
    return writer.run_dir


def export_nul_csv_cases(root: Path) -> dict[str, Path]:
    out: dict[str, Path] = {}
    plot_dir = root / "plot_nul"
    plot_dir.mkdir(parents=True)
    plot_csv = plot_dir / "plot_long.csv"
    export_plot_data(
        plot_csv,
        build_nul_plot_source(),
        format="csv",
        options=ExportOptions(layout="long", delimiter=",", bom=False),
    )
    out["plot_long"] = plot_csv

    run_dir = build_hostile_series_run(
        root / "data_nul",
        "run_nul_1",
        "s_clean",
        unit=NUL_FORMULA_UNIT,
        step_id="\x00=7*6",
    )
    run_dir_out = root / "run_nul"
    run_dir_out.mkdir(parents=True)
    run_csv = run_dir_out / "run_long.csv"
    export_run_data(
        run_csv,
        run_dir,
        format="csv",
        options=ExportOptions(layout="long", delimiter=",", bom=False),
    )
    out["run_long"] = run_csv
    return out


def export_header_csv_cases(root: Path) -> dict[str, Path]:
    out: dict[str, Path] = {}
    plot_src = PlotSeriesSource(
        series={
            HEADER_FORMULA_SERIES: ((0.0, 1.0), (1.0, 2.0)),
            "clean_s": ((0.0, 3.0), (1.0, 4.0)),
        },
        series_order=(HEADER_FORMULA_SERIES, "clean_s"),
        title="hdr_plot",
    )
    for layout in ("rows", "aligned"):
        target = root / f"hdr_plot_{layout}.csv"
        export_plot_data(
            target,
            plot_src,
            format="csv",
            options=ExportOptions(layout=layout, delimiter=","),
        )
        out[f"plot_{layout}"] = target

    run_dir = build_hostile_series_run(
        root / "data_hdr",
        "run_hdr_1",
        HEADER_FORMULA_SERIES,
    )
    run_csv = root / "hdr_run_rows.csv"
    export_run_data(
        run_csv,
        run_dir,
        format="csv",
        options=ExportOptions(layout="rows", delimiter=","),
    )
    out["run_rows"] = run_csv
    return out
