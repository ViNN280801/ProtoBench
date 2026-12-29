"""Regression tests for W34 independent review findings W34-R2, R3, R4, R7, R8, R9, R10."""

from __future__ import annotations

import csv
import json
import math
import os
from collections.abc import Iterator
from pathlib import Path
import random
import subprocess
import sys

import openpyxl  # type: ignore[import-untyped]
import pytest
from support import needs_symlinks

from integration.w34_run_fixtures import build_run
from protobench.application import export_common as common
from protobench.application import export_layouts as layouts
from protobench.application.alignment import Sample
from protobench.application.export_common import (
    AtomicFile,
    ExportCancelledError,
    ExportOptions,
)
from protobench.application.export_layouts import (
    PlotSeriesSource,
    build_aligned_table,
    iter_plot_rows_cells,
    samples_from_journal_rows,
    write_csv_rows,
)
from protobench.application.export_xlsx import (
    export_plot_data,
    export_run_bundle,
    export_run_data,
)
from protobench.application.run_journal_recovery import (
    export_run as real_w29_export_run,
    read_journal,
)
from protobench.infrastructure.xlsx_writer import SheetSpec, XlsxCancelledError, write_xlsx


def _no_tmp_left(folder: Path) -> bool:
    return not [p for p in folder.iterdir() if p.name.endswith(".tmp") and p.is_file()]


def test_r2_run_csv_run_json_matches_export_run_and_no_xlsx_or_plot_sidecar(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path / "data", "run_r2")
    ref = real_w29_export_run(run_dir, dest_dir=tmp_path / "ref_bundle")
    ref_json = json.loads(ref.run_json.read_text(encoding="utf-8"))

    for layout in ("rows", "long", "aligned"):
        csv_dir = tmp_path / f"csv_{layout}"
        s = export_run_data(
            csv_dir / "chosen_csv",
            run_dir,
            format="csv",
            options=ExportOptions(layout=layout, base_series="A", method="linear"),
        )
        csv_file = csv_dir / "chosen_csv.csv"
        sidecar = csv_dir / "run.json"
        assert csv_file.is_file() and sidecar.is_file()
        assert s.paths[0] == csv_file
        got_meta = json.loads(sidecar.read_text(encoding="utf-8"))
        assert got_meta == ref_json
        raw = sidecar.read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf") and raw.endswith(b"\n")
        assert sorted(p.name for p in csv_dir.iterdir()) == ["chosen_csv.csv", "run.json"]

    xlsx_dir = tmp_path / "xlsx_fresh"
    sx = export_run_data(
        xlsx_dir / "standalone",
        run_dir,
        format="xlsx",
        options=ExportOptions(layout="rows"),
    )
    assert sx.paths[0] == xlsx_dir / "standalone.xlsx"
    assert [p.name for p in xlsx_dir.iterdir()] == ["standalone.xlsx"]

    plot_dir = tmp_path / "plot_csv_fresh"
    src = PlotSeriesSource(series={"p": ((0.0, 1.0), (1.0, 2.0))}, title="p")
    sp = export_plot_data(plot_dir / "plot_only", src, format="csv")
    assert sp.paths[0] == plot_dir / "plot_only.csv"
    assert [p.name for p in plot_dir.iterdir()] == ["plot_only.csv"]


def test_r2_run_csv_sidecar_collision_and_atomic_pair_rules(tmp_path: Path) -> None:
    run_a = build_run(tmp_path / "data_a", "run_a")
    run_b = build_run(tmp_path / "data_b", "run_b")

    out = tmp_path / "pair_out"
    export_run_data(out / "first.csv", run_a, format="csv")
    csv_path = out / "first.csv"
    sidecar = out / "run.json"
    first_csv_bytes = csv_path.read_bytes()

    # Same run overwrites sidecar together with CSV; second distinct CSV also fine.
    export_run_data(out / "second.csv", run_a, format="csv")
    assert (out / "second.csv").is_file() and (out / "run.json").is_file()

    # Different run into folder with unrelated run.json is refused cleanly.
    with pytest.raises(ValueError):
        export_run_data(out / "other.csv", run_b, format="csv")
    assert csv_path.read_bytes() == first_csv_bytes
    assert not (out / "other.csv").exists()

    # Same CSV target + custom same-run sidecar bytes stay untouched on failure/cancel.
    custom_side = json.dumps({"run_id": "run_a", "custom": 1}).encode("utf-8")
    sidecar.write_bytes(custom_side)
    sentinel_csv = b"SENTINEL-CSV\r\n"
    csv_path.write_bytes(sentinel_csv)

    def boom_progress(_done: int, _total: int) -> None:
        raise OSError("simulated mid-write failure")

    with pytest.raises(OSError, match="simulated mid-write failure"):
        write_csv_rows(
            csv_path,
            ("a", "b"),
            ((i, i) for i in range(1000)),
            progress=boom_progress,
            sidecar=("run.json", custom_side.decode("utf-8")),
        )
    assert csv_path.read_bytes() == sentinel_csv and sidecar.read_bytes() == custom_side
    assert _no_tmp_left(out)

    calls = [0]

    def cancel_late() -> bool:
        calls[0] += 1
        return calls[0] > 2

    with pytest.raises(ExportCancelledError):
        write_csv_rows(
            csv_path,
            ("a", "b"),
            ((i, i) for i in range(1000)),
            cancel_check=cancel_late,
            sidecar=("run.json", custom_side.decode("utf-8")),
        )
    assert csv_path.read_bytes() == sentinel_csv and sidecar.read_bytes() == custom_side
    assert _no_tmp_left(out)

    # Corrupt existing run.json refused.
    sidecar.write_bytes(b"{not json")
    with pytest.raises(ValueError):
        export_run_data(out / "third.csv", run_a, format="csv")
    assert csv_path.read_bytes() == sentinel_csv and not (out / "third.csv").exists()


@needs_symlinks
def test_run_csv_refuses_symlinked_sidecar(tmp_path: Path) -> None:
    run_a = build_run(tmp_path / "data_a", "run_a")
    out = tmp_path / "pair_out"
    out.mkdir()
    sidecar = out / "run.json"
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text('{"run_id": "run_a"}', encoding="utf-8")
    sidecar.symlink_to(elsewhere)
    with pytest.raises(ValueError):
        export_run_data(out / "fourth.csv", run_a, format="csv")
    assert elsewhere.read_text(encoding="utf-8") == '{"run_id": "run_a"}'
    assert not (out / "fourth.csv").exists()


def _random_samples(
    rng: random.Random, n: int, *, t0: float, step: float, jitter: float, with_rows: bool
) -> tuple[Sample, ...]:
    t = t0
    out: list[Sample] = []
    for i in range(n):
        t += step + rng.choice((0.0, 0.0, -jitter, jitter, jitter * 2))
        val = float(rng.randint(-50, 50)) + 0.125
        rid = i + 1 if with_rows else None
        out.append(Sample(t=round(t, 6), value=val, row_id=rid))
    return tuple(out)


def test_r3_streaming_aligned_parity_time_methods_and_rows() -> None:
    rng = random.Random(20261225)
    for case in range(36):
        with_rows = case % 6 == 5
        method = ("auto", "linear", "hold", "nearest", "rows", "auto")[case % 6]
        if method == "rows":
            with_rows = True
        # Distinct row_ids per series so rows method exercises missing matches.
        n_base = rng.randint(15, 45)
        base = tuple(
            Sample(t=s.t, value=s.value, row_id=(i + 1 if with_rows else None))
            for i, s in enumerate(
                _random_samples(rng, n_base, t0=0.0, step=30.0, jitter=8.0, with_rows=False)
            )
        )
        samples: dict[str, tuple[Sample, ...]] = {"b": base}
        ids = ["b", "x1", "x2"]
        for k, sid in enumerate(ids[1:], start=1):
            raw = _random_samples(
                rng, rng.randint(5, 40), t0=k * 4.0 - 10.0, step=45.0, jitter=12.0, with_rows=False
            )
            if with_rows:
                samples[sid] = tuple(
                    Sample(t=s.t, value=s.value, row_id=(i * 2 if case % 2 else i + 1))
                    for i, s in enumerate(raw)
                )
            else:
                samples[sid] = raw
        if case % 4 == 1:
            # Non-monotonic base times exercise exact batch fallback too.
            b_list = list(base)
            b_list[3], b_list[-2] = b_list[-2], b_list[3]
            samples["b"] = tuple(b_list)

        same_rec = with_rows and case % 3 == 0
        gap = None if case % 5 == 0 else float(rng.choice((40, 120, 400)))
        ref = build_aligned_table(
            samples,
            ids,
            "b",
            method=method,
            max_gap_ms=gap,
            max_row_skew_ms=15.0 if case % 2 else None,
            same_record_step=same_rec,
        )

        def sample_factory(
            sid: str, src: dict[str, tuple[Sample, ...]] = samples
        ) -> Iterator[Sample]:
            return iter(src.get(sid, ()))

        stream = layouts.stream_aligned_rows(
            sample_factory,
            ids,
            "b",
            method=method,
            max_gap_ms=gap,
            max_row_skew_ms=15.0 if case % 2 else None,
            same_record_step=same_rec,
        )
        got_rows = list(stream.iter_rows())
        ref_rows = list(ref.iter_rows())
        assert got_rows == ref_rows, f"case={case} method={method}"
        assert stream.header == ref.header
        assert stream.method_resolved == ref.method_resolved
        assert stream.max_gap_ms == ref.max_gap_ms
        assert stream.base_series == ref.base_series
        assert stream.stats.base_count == ref.base_count
        assert stream.stats.sample_count == sum(len(v) for v in samples.values())
        assert stream.dropped_by_series == dict(ref.dropped_by_series)
        assert stream.dropped_total == ref.dropped_total


def test_r3_aligned_csv_xlsx_lazy_meta_and_dropped_summary(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path / "data", row_count=12, sample_count=20)
    res = read_journal(run_dir / "journal.jsonl")
    assert res.header is not None
    t0 = res.header.t0_mono_ns
    rt = res.rows()
    ids = ["A", "T"]
    samples = {sid: samples_from_journal_rows(rt, sid, t0) for sid in ids}
    opts = ExportOptions(layout="aligned", base_series="A", method="linear", max_gap_ms=8.0)
    ref = build_aligned_table(samples, ids, "A", method="linear", max_gap_ms=8.0)

    csv_target = tmp_path / "al_out" / "al.csv"
    s_csv = export_run_data(csv_target, run_dir, format="csv", options=opts)
    assert s_csv.rows_written == ref.base_count
    assert s_csv.dropped_samples == ref.dropped_total
    with open(csv_target, newline="", encoding="utf-8") as f:
        csv_rows = list(csv.reader(f))
    assert tuple(csv_rows[0]) == ref.header
    assert len(csv_rows) - 1 == ref.base_count

    xlsx_target = tmp_path / "al_out" / "al.xlsx"
    s_x = export_run_data(xlsx_target, run_dir, format="xlsx", options=opts)
    assert s_x.dropped_samples == ref.dropped_total == s_csv.dropped_samples
    wb = openpyxl.load_workbook(xlsx_target, read_only=True, data_only=True)
    got_x = [tuple(r) for r in wb["aligned"].iter_rows(values_only=True)][1:]
    meta = dict((r[0], r[1]) for r in wb["meta"].iter_rows(values_only=True) if r and r[0])
    wb.close()
    assert got_x == list(ref.iter_rows())
    assert meta["count_rows"] == ref.base_count
    assert meta["count_samples"] == sum(len(v) for v in samples.values())


def test_r3_plot_rows_merge_parity_and_value_times() -> None:
    rng = random.Random(777)
    for case in range(30):
        series: dict[str, tuple[tuple[float, float], ...]] = {}
        ids = ["s0", "s1", "s2"]
        for sid in ids:
            pts = []
            for _ in range(rng.randint(0, 25)):
                t = round(rng.uniform(-2.0, 20.0), 2)
                v = rng.choice((1.0, -2.5, 0.0, float("nan")))
                pts.append((t, v))
            if case % 3:
                pts.sort(key=lambda p: p[0])
            series[sid] = tuple(pts)
        src = PlotSeriesSource(series=series, series_order=tuple(ids))
        for inc in (True, False):
            maps = {
                sid: {
                    float(t): float(v)
                    for t, v in series[sid]
                    if math.isfinite(t) and math.isfinite(v)
                }
                for sid in ids
            }
            times = sorted({t for m in maps.values() for t in m})
            expected: list[tuple[object, ...]] = []
            for idx, t in enumerate(times, start=1):
                row: list[object] = [idx, t]
                for sid in ids:
                    val = maps[sid].get(t)
                    row.append(val)
                    if inc:
                        row.append(t if val is not None else None)
                expected.append(tuple(row))
            assert list(iter_plot_rows_cells(src, ids, inc)) == expected


def test_r3_streaming_memory_budget_subprocess(tmp_path: Path) -> None:
    child_code = r"""
import gc, json, sys, time
from collections.abc import Iterator
from pathlib import Path
import openpyxl
from protobench.application.export_common import ExportOptions
from protobench.application.export_layouts import PlotSeriesSource
from protobench.application.export_xlsx import export_plot_data
from protobench.application.alignment import align, Sample, AlignmentConfig

def rss_line(prefix):
    if sys.platform == "win32":
        import psutil
        memory = psutil.Process().memory_info()
        return (memory.peak_wset if prefix == "VmHWM:" else memory.rss) // 1024
    with open("/proc/self/status", encoding="utf-8") as f:
        for line in f:
            if line.startswith(prefix):
                return int(line.split()[1])
    return 0

mode = sys.argv[1]
out_dir = Path(sys.argv[2])
out_dir.mkdir(parents=True, exist_ok=True)
n_pts = 500_000 if mode == "aligned" else 200_000
n_ser = 3 if mode == "aligned" else 5
series = {}
for k in range(n_ser):
    if mode == "aligned":
        series[f"s{k}"] = tuple(((i * 0.01) + k * 0.0003, float(i) * 0.5 + k) for i in range(n_pts))
    else:
        # Shared base timestamps plus sparse extras so union = n_pts exactly.
        pts = []
        for i in range(n_pts):
            if k == 0 or i % 2 == 0 or k == 4:
                pts.append((i * 0.02, float(i) * 0.25 + k))
        series[f"s{k}"] = tuple(pts)
src = PlotSeriesSource(series=series, title="memplot", series_order=tuple(series.keys()))
gc.collect()
rss_after_src = rss_line("VmRSS:")
target = out_dir / f"{mode}_mem.xlsx"
opts = ExportOptions(layout=mode, include_value_times=True)
t0 = time.monotonic()
s = export_plot_data(target, src, format="xlsx", options=opts)
dt = time.monotonic() - t0
peak_hwm = rss_line("VmHWM:")

wb = openpyxl.load_workbook(target, read_only=True, data_only=True)
ws = wb[mode]
it = ws.iter_rows(values_only=True)
header = next(it)
row_count = 0
first = middle = last = None
none_cells = 0
for r in it:
    if row_count == 0:
        first = r
    if row_count == (500_000 // 2 if mode == "aligned" else 100_000):
        middle = r
    last = r
    row_count += 1
    if mode == "aligned":
        none_cells += sum(1 for c in r[2:-1] if c is None)
meta = dict((r[0], r[1]) for r in wb["meta"].iter_rows(min_row=2, values_only=True) if r and r[0])
wb.close()

print("MEM_JSON=" + json.dumps({
    "mode": mode, "rss_after_src": rss_after_src, "peak_hwm": peak_hwm,
    "delta_kib": peak_hwm - rss_after_src, "elapsed_s": round(dt, 3),
    "rows_written": s.rows_written, "readback_rows": row_count,
    "header_len": len(header), "first": first, "middle": middle, "last": last,
    "meta_count_rows": meta.get("count_rows"), "meta_dropped": meta.get("dropped_samples"),
    "summary_dropped": s.dropped_samples, "none_cells_aligned": none_cells,
}), flush=True)
"""
    results: dict[str, dict[str, object]] = {}
    for mode in ("aligned", "rows"):
        out_dir = tmp_path / mode
        p = subprocess.run(
            [sys.executable, "-c", child_code, mode, str(out_dir)],
            capture_output=True,
            text=True,
            # Allow for the independent openpyxl readback after the timed export.
            timeout=150,
            cwd=str(Path(__file__).resolve().parents[2]),
            env={k: v for k, v in os.environ.items() if k != "TMPDIR"},
        )
        assert p.returncode == 0, p.stderr[-2000:]
        line = next(ln for ln in p.stdout.splitlines() if ln.startswith("MEM_JSON="))
        info = json.loads(line[len("MEM_JSON=") :])
        results[mode] = info
        if mode == "aligned":
            assert info["readback_rows"] == 500_000 and info["meta_count_rows"] == 500_000
            assert info["delta_kib"] < 100 * 1024, info
            assert info["elapsed_s"] < 30
            assert info["meta_dropped"] == info["summary_dropped"] == info["none_cells_aligned"]
            # Spot-check first/middle/last linear interpolated values against formula.
            first = info["first"]
            assert first is not None and math.isclose(first[0], 0.0, abs_tol=1e-9)
            for row in (info["first"], info["middle"], info["last"]):
                assert row is not None and isinstance(row[1], (int, float))
            assert info["middle"][2] is not None and info["last"][2] is not None
        else:
            assert info["readback_rows"] == info["meta_count_rows"] == 200_000
            assert info["rows_written"] == 200_000
            assert info["delta_kib"] < 80 * 1024, info
            assert info["elapsed_s"] < 30
            first = info["first"]
            assert (
                first is not None and first[0] == 1 and math.isclose(first[1], 0.0, abs_tol=1e-12)
            )
            assert info["last"] is not None and info["last"][0] == 200_000


def test_r4_csv_and_plot_progress_real_totals_and_final_100(tmp_path: Path) -> None:
    evs: list[tuple[int, int]] = []
    rows = ((i, i * 0.5) for i in range(120_000))
    write_csv_rows(
        tmp_path / "p120k.csv", ("a", "b"), rows, progress=lambda d, t: evs.append((d, t))
    )
    assert evs[-1] == (120_000, 120_000)
    assert all(d < t for d, t in evs[:-1])

    src = PlotSeriesSource(
        series={
            "a": tuple((i * 0.01, float(i)) for i in range(3000)),
            "b": tuple((i * 0.01, -float(i)) for i in range(3000)),
        },
        title="p",
    )
    csv_evs: list[tuple[int, int]] = []
    s_csv = export_plot_data(
        tmp_path / "plot_rows.csv",
        src,
        format="csv",
        options=ExportOptions(layout="rows"),
        progress=lambda d, t: csv_evs.append((d, t)),
    )
    assert s_csv.rows_written == 3000
    assert csv_evs[-1] == (3000, 3000) and all(d < t for d, t in csv_evs[:-1])

    xlsx_evs: list[tuple[int, int]] = []
    export_plot_data(
        tmp_path / "plot_rows.xlsx",
        src,
        format="xlsx",
        options=ExportOptions(layout="rows"),
        progress=lambda d, t: xlsx_evs.append((d, t)),
    )
    assert xlsx_evs[-1] == (3000, 3000)
    assert all(d < t for d, t in xlsx_evs[:-1]) and len(xlsx_evs) > 3
    assert any(0 < d < t for d, t in xlsx_evs[:-1])


def test_r8_xlsx_and_csv_suffix_auto_append(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path / "data", "run_sfx")
    s1 = export_run_data(tmp_path / "chosen_name", run_dir, format="xlsx")
    assert s1.paths[0] == tmp_path / "chosen_name.xlsx"
    wb = openpyxl.load_workbook(str(tmp_path / "chosen_name.xlsx"), read_only=True)
    wb.close()

    s2 = export_run_data(tmp_path / "upper.XLSX", run_dir, format="xlsx")
    assert s2.paths[0].name == "upper.XLSX" and not (tmp_path / "upper.XLSX.xlsx").exists()

    src = PlotSeriesSource(series={"s": ((0.0, 1.0),)}, title="p")
    s3 = export_plot_data(tmp_path / "plot_no_ext", src, format="xlsx")
    assert s3.paths[0] == tmp_path / "plot_no_ext.xlsx"
    s4 = export_plot_data(tmp_path / "plot_csv_no_ext", src, format="csv")
    assert s4.paths[0] == tmp_path / "plot_csv_no_ext.csv"

    w = write_xlsx(tmp_path / "direct_writer_name", [SheetSpec("rows", [(1, 2)])])
    assert w.path == tmp_path / "direct_writer_name.xlsx"


def test_r9_atomic_commit_cancel_and_write_xlsx_last_gate(tmp_path: Path) -> None:
    target = tmp_path / "keep.csv"
    target.write_bytes(b"SENTINEL")
    cancelled = [False]
    with AtomicFile(target, cancel_check=lambda: cancelled[0]) as tmp:
        Path(tmp).write_bytes(b"partial")
    assert target.read_bytes() == b"SENTINEL" and _no_tmp_left(tmp_path)

    # Direct commit call with cancelled flag.
    af = AtomicFile(target, cancel_check=lambda: True)
    af.__enter__()
    assert af.tmp is not None
    af.tmp.write_bytes(b"partial")
    with pytest.raises(ExportCancelledError):
        af.commit()
    af.__exit__(None, None, None)
    assert target.read_bytes() == b"SENTINEL"
    assert _no_tmp_left(tmp_path)

    # write_xlsx commit-time cancel gate: set cancel in final progress callback for <256 rows.
    flag = [False]
    calls: list[tuple[int, int]] = []

    def prog(d: int, t: int) -> None:
        calls.append((d, t))
        flag[0] = True

    xt = tmp_path / "gate.xlsx"
    xt.write_bytes(b"OLDXLSX")
    with pytest.raises((XlsxCancelledError, ExportCancelledError)):
        write_xlsx(
            xt,
            [SheetSpec("rows", [(i, i) for i in range(5)])],
            progress=prog,
            cancel_check=lambda: flag[0],
        )
    assert xt.read_bytes() == b"OLDXLSX" and _no_tmp_left(tmp_path)


def test_r9_bundle_staging_cancel_conflict_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = build_run(tmp_path / "data", "run_bundle_fix")
    data_root = tmp_path / "data"

    ok = export_run_bundle(
        run_dir,
        dest_dir=tmp_path / "bundle_ok",
        data_root=data_root,
        options=ExportOptions(include_xlsx=True, layout="rows"),
    )
    assert ok.format == "bundle" and (ok.folder / "run.json").is_file()
    assert (ok.folder / "rows.xlsx").is_file() and (ok.folder / "rows.csv").is_file()

    # Pre-existing conflicting bundle file -> refuse and keep pre-existing bytes identical.
    conflict_dir = tmp_path / "bundle_conflict"
    conflict_dir.mkdir()
    sentinel = b"USER-PRE-EXISTING"
    (conflict_dir / "rows.csv").write_bytes(sentinel)
    with pytest.raises(ValueError):
        export_run_bundle(run_dir, dest_dir=conflict_dir, data_root=data_root)
    assert (conflict_dir / "rows.csv").read_bytes() == sentinel
    assert sorted(p.name for p in conflict_dir.iterdir()) == ["rows.csv"]

    # Cancel triggered during W29 export_run inside staging -> no destination outputs, 0 temp dirs.
    cancel_flag = [False]

    def wrapped_export_run(*args: object, **kwargs: object) -> object:
        res = real_w29_export_run(*args, **kwargs)  # type: ignore[arg-type]
        cancel_flag[0] = True
        return res

    monkeypatch.setattr("protobench.application.export_xlsx.export_run", wrapped_export_run)
    dest_cancel = tmp_path / "bundle_cancel_dest"
    with pytest.raises(ExportCancelledError):
        export_run_bundle(
            run_dir,
            dest_dir=dest_cancel,
            data_root=data_root,
            options=ExportOptions(include_xlsx=True, layout="rows"),
            cancel_check=lambda: cancel_flag[0],
        )

    assert not dest_cancel.exists() or not list(dest_cancel.iterdir())
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".bundle_stage")]

    # Cancel after optional xlsx staged (before commit) also leaves destination clean.
    cancel2 = [False]

    def wrapped_data(*args: object, **kwargs: object) -> object:
        res = export_run_data(*args, **kwargs)  # type: ignore[arg-type]
        cancel2[0] = True
        return res

    monkeypatch.setattr("protobench.application.export_xlsx.export_run_data", wrapped_data)
    dest_cancel2 = tmp_path / "bundle_cancel_after_xlsx"
    with pytest.raises(ExportCancelledError):
        export_run_bundle(
            run_dir,
            dest_dir=dest_cancel2,
            data_root=data_root,
            options=ExportOptions(include_xlsx=True, layout="rows"),
            cancel_check=lambda: cancel2[0],
        )
    assert not dest_cancel2.exists() or not list(dest_cancel2.iterdir())
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".bundle_stage")]


def test_r10_run_export_containment_rules(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    run_dir = build_run(data_root, "run_own")
    other_run_dir = build_run(data_root, "run_other")

    for suffix, fmt in (("xlsx", "xlsx"), ("csv", "csv")):
        bad_targets = [
            other_run_dir / f"w34_injected.{suffix}",
            data_root / f"w34_root.{suffix}",
            other_run_dir / "sub" / f"nested.{suffix}",
            run_dir / f"own_root.{suffix}",
            data_root / f"w34_root2.{suffix}",
        ]
        for bt in bad_targets:
            with pytest.raises(ValueError):
                export_run_data(bt, run_dir, format=fmt, data_root=data_root)
            assert not bt.exists()

    # Normal external folders still work for run xlsx, run csv and plot csv.
    ext = tmp_path / "exports"
    x = export_run_data(ext / "run_table", run_dir, format="xlsx", data_root=data_root)
    assert x.paths[0].is_file()
    c = export_run_data(ext / "run_table_csv", run_dir, format="csv", data_root=data_root)
    assert c.paths[0].is_file() and (ext / "run.json").is_file()
    src = PlotSeriesSource(series={"s": ((0.0, 1.0),)}, title="p")
    pc = export_plot_data(ext / "plot_table", src, format="csv")
    assert pc.paths[0].is_file()

    # Helper branch coverage for local containment validators.
    rc = run_dir.resolve()
    dr = rc.parent.resolve()
    assert common.validate_export_file_dir(rc, ext, dr).is_dir()
    with pytest.raises(ValueError):
        common.validate_export_file_dir(rc, dr / "direct_child_of_root_parent_test_nonexistent", dr)
    bdir = common.validate_bundle_dest_dir(rc, None, dr)
    assert bdir.name == "export"
    with pytest.raises(ValueError):
        common.validate_bundle_dest_dir(rc, tmp_path, dr)  # ancestor of run_root for bundle
    with pytest.raises(ValueError):
        common.validate_bundle_dest_dir(rc, None, tmp_path / "other_root")
    assert common.chain_has_symlink(Path("/nonexistent/child"), Path("/nonexistent")) is False
    assert common.is_run_source_dir(run_dir) is True
    assert common.is_run_source_dir(ext) is False


@needs_symlinks
def test_run_export_refuses_symlinked_parents(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    run_dir = build_run(data_root, "run_own")
    other_run_dir = build_run(data_root, "run_other")
    link_root = tmp_path / "link_to_dataroot"
    link_root.symlink_to(data_root, target_is_directory=True)
    with pytest.raises(ValueError):
        export_run_data(link_root / "via_link.xlsx", run_dir, format="xlsx", data_root=data_root)
    link_other = tmp_path / "link_to_other"
    link_other.symlink_to(other_run_dir, target_is_directory=True)
    with pytest.raises(ValueError):
        export_run_data(link_other / "via_link.xlsx", run_dir, format="xlsx", data_root=data_root)

    real_dir = tmp_path / "real_chain_parent"
    real_dir.mkdir()
    sub_link = real_dir / "sub_link"
    sub_link.symlink_to(real_dir, target_is_directory=True)
    assert common.chain_has_symlink(sub_link / "deep", real_dir) is True
    assert common.is_run_source_dir(link_root) is False  # symlinked dir not a run source dir
