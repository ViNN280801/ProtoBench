"""Shared typed row iterators for ES 6.4 layouts ``rows``, ``long`` and ``aligned``.

Pure Python (stdlib, domain and public W29/W33 application APIs only, no Qt, no
``openpyxl``). Numeric cells are ``int``/``float`` (negatives never pass through the
formula guard); text cells are ``str`` and receive the BOM-safe formula guard only
when rendered to CSV (XLSX writer applies the identical guard on strings).

Schemas (canonical English headers independent of UI locale):
- ``rows``: ``row, t_s, <series>, [t_<series>_s], ...`` (ES 6.4 exact header).
- ``long``: ``t_s, series, value, unit, role, row, step, t_tx_s, t_rx_s``.
- ``aligned``: ``t_s, <base series>, <other series in ordered ids order>, row_skew_ms``.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
import csv
from dataclasses import dataclass, field
import math
from pathlib import Path

from protobench.application.alignment import AlignmentConfig, Sample, align
from protobench.application.export_common import (
    AtomicFile,
    CancelCheck,
    CellValue,
    ExportSummary,
    ProgressCallback,
    check_cancel,
    report_progress,
)
from protobench.application.run_journal_recovery import JournalReadResult
from protobench.domain.alignment import default_max_gap_ms
from protobench.domain.program.journal import (
    LONG_CSV_HEADER,
    RECORDING_FILENAME,
    JournalHeader,
    JournalRecord,
    RowRecord,
    format_csv_number,
    rows_csv_header,
    validate_csv_delimiter,
)

LONG_HEADER: tuple[str, ...] = tuple(LONG_CSV_HEADER)


@dataclass(frozen=True, slots=True)
class PlotSeriesSource:
    """Full stored plot series buffers: ``series`` maps series id to ``(t_s, value)``."""

    series: Mapping[str, tuple[tuple[float, float], ...]]
    units: Mapping[str, str] = field(default_factory=lambda: dict[str, str]())
    roles: Mapping[str, str] = field(default_factory=lambda: dict[str, str]())
    series_order: tuple[str, ...] = ()
    title: str = ""
    dropped_samples: int = 0

    def ordered_ids(self) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for sid in (*self.series_order, *self.series.keys()):
            if sid not in seen and sid in self.series:
                seen.add(sid)
                out.append(sid)
        return out


@dataclass(frozen=True, slots=True)
class AlignedTable:
    header: tuple[str, ...]
    series_order: tuple[str, ...]
    base_series: str
    method_requested: str
    method_resolved: str
    max_gap_ms: float
    max_row_skew_ms: float | None
    dropped_by_series: Mapping[str, int]
    dropped_total: int
    base_count: int
    columns: tuple[tuple[CellValue, ...], ...]

    def iter_rows(self) -> Iterator[tuple[CellValue, ...]]:
        return iter(zip(*self.columns, strict=True))


def guard_formula_text(text: str) -> str:
    """BOM-safe AD 6.7 text guard: strips leading U+FEFF and prefixes risky text."""
    cleaned = text.lstrip("\ufeff")
    if cleaned.startswith(("\t", "\r", "\n")) or cleaned.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + cleaned
    return cleaned


def csv_cell_text(value: CellValue) -> str:
    """Serialize one typed cell for CSV (numbers unprefixed, text guarded)."""
    if value is None:
        return ""
    if isinstance(value, str):
        return guard_formula_text(value)
    if isinstance(value, bool):
        return "1.0" if value else "0.0"
    return format_csv_number(value)


def _finite_or_none(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def _parse_float_or_none(text: str) -> float | None:
    s = text.strip()
    if not s:
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def ns_to_seconds(offset_ns: int | None) -> float | None:
    if offset_ns is None or isinstance(offset_ns, bool):
        return None
    seconds = round(offset_ns / 1_000_000_000.0, 9)
    return 0.0 if seconds == 0 else seconds


def ordered_series_ids(header: JournalHeader | None, rows: Sequence[RowRecord]) -> list[str]:
    """Deterministic series order: header series then sorted extra row keys."""
    out: list[str] = []
    seen: set[str] = set()
    if header is not None:
        for meta in header.series:
            if meta.id not in seen:
                seen.add(meta.id)
                out.append(meta.id)
    extras: set[str] = set()
    for row in rows:
        for sid in row.values:
            if sid not in seen:
                extras.add(sid)
    out.extend(sorted(extras))
    return out


def rows_layout_header(
    series_ids: Sequence[str], include_value_times: bool = True
) -> tuple[str, ...]:
    return tuple(rows_csv_header(list(series_ids), include_value_times))


def aligned_series_order(series_ids: Sequence[str], base_series: str) -> list[str]:
    base = base_series or (series_ids[0] if series_ids else "")
    ordered = [base] if base else []
    for sid in series_ids:
        if sid != base and sid not in ordered:
            ordered.append(sid)
    return ordered


def aligned_layout_header(series_ids: Sequence[str], base_series: str) -> tuple[str, ...]:
    return ("t_s", *aligned_series_order(series_ids, base_series), "row_skew_ms")


def iter_journal_rows_cells(
    rows: Iterable[RowRecord],
    series_ids: Sequence[str],
    t0_mono_ns: int,
    include_value_times: bool = True,
) -> Iterator[tuple[CellValue, ...]]:
    for row in rows:
        out: list[CellValue] = [row.row_id, ns_to_seconds(row.t_run_ns)]
        for sid in series_ids:
            out.append(_finite_or_none(row.values.get(sid)))
            if include_value_times:
                vt = row.value_times_ns.get(sid)
                out.append(ns_to_seconds(vt - t0_mono_ns if vt is not None else None))
        yield tuple(out)


def iter_journal_sample_long_cells(
    records: Iterable[JournalRecord], t0_mono_ns: int
) -> Iterator[tuple[CellValue, ...]]:
    for rec in records:
        if rec.type != "sample":
            continue
        d = rec.data
        t_mono = d.get("t_mono_ns")
        t_offset: int | None = None
        if isinstance(t_mono, int) and not isinstance(t_mono, bool):
            t_offset = t_mono - t0_mono_ns
        else:
            t_offset = rec.run_ns
        raw_series = d.get("series")
        raw_unit = d.get("unit")
        raw_role = d.get("role")
        raw_step = d.get("step_id")
        series = raw_series if isinstance(raw_series, str) else ""
        unit = raw_unit if isinstance(raw_unit, str) else ""
        role = raw_role if isinstance(raw_role, str) else ""
        step = raw_step if isinstance(raw_step, str) else ""
        rid_raw = d.get("row_id")
        rid = (
            rid_raw
            if isinstance(rid_raw, int) and not isinstance(rid_raw, bool) and rid_raw > 0
            else None
        )
        t_tx = d.get("t_tx_ns")
        t_rx = d.get("t_rx_ns")
        yield (
            ns_to_seconds(t_offset),
            series,
            _finite_or_none(d.get("value")),
            unit,
            role,
            rid,
            step,
            ns_to_seconds(
                t_tx - t0_mono_ns if isinstance(t_tx, int) and not isinstance(t_tx, bool) else None
            ),
            ns_to_seconds(
                t_rx - t0_mono_ns if isinstance(t_rx, int) and not isinstance(t_rx, bool) else None
            ),
        )


def recording_delimiter(path: Path) -> str | None:
    """Return the recording CSV delimiter when the file is a valid recording, else None."""
    if not path.is_file() or path.is_symlink():
        return None
    with open(path, "rb") as probe:
        first = probe.readline(4096).decode("utf-8-sig", errors="replace").rstrip("\r\n")
    for delim in (",", ";", "\t"):
        probe_row = next(csv.reader([first], delimiter=delim), None)
        if probe_row is not None and tuple(probe_row) == LONG_HEADER:
            return delim
    return None


def iter_recording_long_cells(path: Path, delimiter: str) -> Iterator[tuple[CellValue, ...]]:
    with open(path, "r", encoding="utf-8-sig", newline="", errors="replace") as f:
        reader = csv.reader(f, delimiter=delimiter)
        next(reader, None)
        while True:
            try:
                row = next(reader, None)
            except csv.Error:
                return
            if row is None:
                return
            if len(row) != len(LONG_HEADER):
                continue
            row_s = row[5].strip()
            rid: int | None = None
            if row_s and len(row_s) < 20:
                try:
                    parsed = int(row_s)
                    rid = parsed if parsed > 0 else None
                except ValueError:
                    rid = None
            yield (
                _parse_float_or_none(row[0]),
                row[1],
                _parse_float_or_none(row[2]),
                row[3],
                row[4],
                rid,
                row[6],
                _parse_float_or_none(row[7]),
                _parse_float_or_none(row[8]),
            )


def journal_long_cells(run_root: Path, res: JournalReadResult) -> Iterator[tuple[CellValue, ...]]:
    """Full stored long samples from recording.csv with journal-sample fallback."""
    header = res.header
    t0 = header.t0_mono_ns if header is not None else 0
    rec_path = run_root / RECORDING_FILENAME
    delim = recording_delimiter(rec_path)
    if delim is not None:
        return iter_recording_long_cells(rec_path, delim)
    return iter_journal_sample_long_cells(res.records, t0)


def iter_plot_rows_cells(
    source: PlotSeriesSource,
    series_ids: Sequence[str],
    include_value_times: bool = True,
) -> Iterator[tuple[CellValue, ...]]:
    maps: dict[str, dict[float, float]] = {
        sid: {
            float(t): float(v)
            for t, v in source.series.get(sid, ())
            if math.isfinite(t) and math.isfinite(v)
        }
        for sid in series_ids
    }
    times = sorted({t for m in maps.values() for t in m})
    for idx, t in enumerate(times, start=1):
        out: list[CellValue] = [idx, float(t)]
        for sid in series_ids:
            val = maps[sid].get(t)
            out.append(val)
            if include_value_times:
                out.append(float(t) if val is not None else None)
        yield tuple(out)


def iter_plot_long_cells(
    source: PlotSeriesSource, series_ids: Sequence[str]
) -> Iterator[tuple[CellValue, ...]]:
    for sid in series_ids:
        unit = source.units.get(sid, "")
        role = source.roles.get(sid, "")
        for t, val in source.series.get(sid, ()):
            if math.isfinite(t) and math.isfinite(val):
                yield (float(t), sid, float(val), unit, role, None, "", None, None)


def samples_from_journal_rows(
    rows: Sequence[RowRecord], sid: str, t0_mono_ns: int
) -> tuple[Sample, ...]:
    out: list[Sample] = []
    for row in rows:
        val = _finite_or_none(row.values.get(sid))
        if val is None:
            continue
        vt = row.value_times_ns.get(sid)
        t_ns = vt if vt is not None else row.t_mono_ns
        out.append(Sample(t=(t_ns - t0_mono_ns) / 1_000_000.0, value=val, row_id=row.row_id))
    return tuple(out)


def samples_from_plot_points(points: Sequence[tuple[float, float]]) -> tuple[Sample, ...]:
    out: list[Sample] = []
    for t_s, val in points:
        if math.isfinite(t_s) and math.isfinite(val):
            out.append(Sample(t=float(t_s) * 1000.0, value=float(val)))
    return tuple(out)


def estimate_period_ms(samples: Sequence[Sample]) -> float | None:
    ts = sorted({s.t for s in samples if math.isfinite(s.t)})
    diffs = [ts[i + 1] - ts[i] for i in range(len(ts) - 1) if ts[i + 1] > ts[i]]
    if not diffs:
        return None
    diffs.sort()
    return float(diffs[len(diffs) // 2])


def build_aligned_table(
    samples: Mapping[str, Sequence[Sample]],
    series_ids: Sequence[str],
    options_base: str,
    *,
    method: str = "auto",
    max_gap_ms: float | None = None,
    max_row_skew_ms: float | None = None,
    same_record_step: bool = False,
) -> AlignedTable:
    """Pure ES 5.5 alignment table: base first, gaps as None, no extrapolation."""
    base = options_base or (series_ids[0] if series_ids else "")
    order = aligned_series_order(list(series_ids), base)
    base_samples = list(samples.get(base, ()))
    periods = [p for p in (estimate_period_ms(samples.get(sid, ())) for sid in order) if p]
    nominal = max(periods) if periods else None
    cfg = AlignmentConfig(
        method=method,
        max_gap_ms=max_gap_ms,
        max_row_skew_ms=max_row_skew_ms,
        nominal_period_x_ms=nominal,
        nominal_period_y_ms=nominal,
        same_record_step=same_record_step,
    )
    resolved_method = cfg.resolve_method().value
    resolved_gap = cfg.resolve_max_gap_ms()

    base_t_col: list[CellValue] = [s.t / 1000.0 for s in base_samples]
    value_cols: list[list[CellValue]] = [[s.value for s in base_samples]]
    skew_col: list[CellValue] = [None] * len(base_samples)
    dropped_by: dict[str, int] = {}

    for sid in order[1:]:
        other_samples = list(samples.get(sid, ()))
        res = align(other_samples, base_samples, cfg)
        col: list[CellValue] = [None] * len(base_samples)
        for pt in res.points:
            if 0 <= pt.base_index < len(col):
                col[pt.base_index] = float(pt.x)
                sk = pt.row_skew_ms
                if sk is not None and math.isfinite(sk):
                    prev = skew_col[pt.base_index]
                    skew_col[pt.base_index] = sk if prev is None else max(float(prev), sk)
        dropped_by[sid] = int(res.dropped_count)
        value_cols.append(col)

    header = ("t_s", *order, "row_skew_ms")
    dropped_total = sum(dropped_by.values())
    value_part = [tuple(c) for c in value_cols] if order else []
    return AlignedTable(
        header=header,
        series_order=tuple(order),
        base_series=base,
        method_requested=method,
        method_resolved=resolved_method,
        max_gap_ms=resolved_gap,
        max_row_skew_ms=max_row_skew_ms,
        dropped_by_series=dropped_by,
        dropped_total=dropped_total,
        base_count=len(base_samples),
        columns=(tuple(base_t_col), *value_part, tuple(skew_col)),
    )


def default_max_gap_for_samples(
    samples: Mapping[str, Sequence[Sample]], series_ids: Sequence[str], base_series: str
) -> float:
    order = aligned_series_order(list(series_ids), base_series)
    periods = [estimate_period_ms(samples.get(sid, ())) for sid in order[:2]]
    return default_max_gap_ms(
        periods[0] if periods else None, periods[1] if len(periods) > 1 else None
    )


def write_csv_rows(
    target: Path | str,
    header: Sequence[str],
    rows: Iterable[Sequence[CellValue]],
    *,
    delimiter: str = ",",
    bom: bool = False,
    protected: Iterable[Path | str] = (),
    progress: ProgressCallback | None = None,
    cancel_check: CancelCheck | None = None,
    layout: str = "",
    dropped_samples: int = 0,
    total_hint: int = 0,
) -> ExportSummary:
    """Stream typed rows to CSV atomically with progress, Cancel and formula guard."""
    validate_csv_delimiter(delimiter)
    encoding = "utf-8-sig" if bom else "utf-8"
    count = 0
    atomic = AtomicFile(target, protected=protected, expected_suffix=".csv")
    with atomic as tmp:
        with open(tmp, "w", encoding=encoding, newline="") as f:
            writer = csv.writer(f, delimiter=delimiter, lineterminator="\r\n")
            writer.writerow(list(header))
            for row in rows:
                if count % 256 == 0:
                    check_cancel(cancel_check)
                writer.writerow([csv_cell_text(c) for c in row])
                count += 1
                if count % 256 == 0:
                    report_progress(progress, count, total_hint or count)
        check_cancel(cancel_check)
        atomic.commit()
    dest = atomic.target
    return ExportSummary(
        paths=(dest,),
        folder=dest.parent,
        format="csv",
        layout=layout,
        rows_written=count,
        dropped_samples=dropped_samples,
    )
