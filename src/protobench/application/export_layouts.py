"""Shared typed row iterators for ES 6.4 layouts ``rows``, ``long`` and ``aligned``.

Pure Python (stdlib, domain and public W29/W33 application APIs only, no Qt, no
``openpyxl``). Numeric cells are ``int``/``float`` (negatives never pass through the
formula guard); text cells are ``str`` and receive the BOM/NUL-safe formula guard
when rendered to CSV (XLSX writer guards strings as inline strings).

Schemas (canonical English headers independent of UI locale):
- ``rows``: ``row, t_s, <series>, [t_<series>_s], ...`` (ES 6.4 exact header).
- ``long``: ``t_s, series, value, unit, role, row, step, t_tx_s, t_rx_s``.
- ``aligned``: ``t_s, <base series>, <other series in ordered ids order>, row_skew_ms``.
"""

from __future__ import annotations

from array import array
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack
import csv
from dataclasses import dataclass, field
from functools import partial
from heapq import merge
import math
from operator import itemgetter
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
    validate_target_path,
)
from protobench.application.run_journal_recovery import JournalReadResult
from protobench.domain.alignment import (
    AlignmentConfigError,
    default_max_gap_ms,
    missing_row_id_issue,
)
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


def _formula_risky(text: str) -> bool:
    return text.startswith(("\t", "\r", "\n")) or text.lstrip().startswith(("=", "+", "-", "@"))


def build_plot_export_source(
    curve_meta: Iterable[tuple[str, str, str]],
    extra_ids: Iterable[str],
    points: Mapping[str, Iterable[tuple[float, float]]],
    *,
    title: str,
    dropped_samples: int = 0,
) -> PlotSeriesSource:
    """Pure packing of curve metadata and per-series points into a plot export source."""
    series_map: dict[str, tuple[tuple[float, float], ...]] = {}
    units: dict[str, str] = {}
    roles: dict[str, str] = {}
    order: list[str] = []
    for sid, unit, role in curve_meta:
        series_map[sid] = tuple(points.get(sid, ()))
        units[sid] = unit
        roles[sid] = role
        order.append(sid)
    for sid in extra_ids:
        if sid not in series_map:
            series_map[sid] = tuple(points.get(sid, ()))
            order.append(sid)
    return PlotSeriesSource(
        series=series_map,
        units=units,
        roles=roles,
        series_order=tuple(order),
        title=title,
        dropped_samples=dropped_samples,
    )


def guard_formula_text(text: str) -> str:
    """BOM/NUL-safe AD 6.7 text guard: strips leading U+FEFF and prefixes risky text.

    Leading NUL/BOM runs that spreadsheet importers skip before a formula trigger
    are stripped before prefixing so a NUL byte cannot bypass the guard. Non-risky
    text (including interior NULs and non-trigger control prefixes) is unchanged.
    """
    cleaned = text.lstrip("\ufeff")
    if _formula_risky(cleaned):
        return "'" + cleaned
    bare = cleaned.lstrip("\x00\ufeff")
    if bare != cleaned and _formula_risky(bare):
        return "'" + bare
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


def recording_has_csv_error(path: Path) -> bool:
    """True when recording.csv hits a csv.Error (matches W29 ``recording_truncated``)."""
    delim = recording_delimiter(path)
    if delim is None:
        return False
    with open(path, "r", encoding="utf-8-sig", newline="", errors="replace") as f:
        reader = csv.reader(f, delimiter=delim)
        next(reader, None)
        while True:
            try:
                row = next(reader, None)
            except csv.Error:
                return True
            if row is None:
                return False


def _points_time_sorted(points: Sequence[tuple[float, float]]) -> bool:
    prev = -math.inf
    for t, v in points:
        if not math.isfinite(t) or not math.isfinite(v):
            continue
        ft = float(t)
        if ft < prev:
            return False
        prev = ft
    return True


def _series_tv_sorted(points: Sequence[tuple[float, float]]) -> Iterator[tuple[float, float]]:
    """Finite ``(t, v)`` with strictly ascending ``t``; last value wins on duplicate ``t``."""
    if not _points_time_sorted(points):
        ordered = sorted(
            ((float(t), float(v)) for t, v in points if math.isfinite(t) and math.isfinite(v)),
            key=itemgetter(0),
        )
        yield from _dedup_last_tv(ordered)
        return
    cur_t: float | None = None
    cur_v = 0.0
    for t, v in points:
        if not math.isfinite(t) or not math.isfinite(v):
            continue
        ft, fv = float(t), float(v)
        if cur_t is None or ft != cur_t:
            if cur_t is not None:
                yield (cur_t, cur_v)
            cur_t = ft
        cur_v = fv
    if cur_t is not None:
        yield (cur_t, cur_v)


def _dedup_last_tv(ordered: Sequence[tuple[float, float]]) -> Iterator[tuple[float, float]]:
    for i, (t, v) in enumerate(ordered):
        if i + 1 == len(ordered) or ordered[i + 1][0] != t:
            yield (t, v)


def _indexed_tv(
    stream: Iterator[tuple[float, float]], idx: int
) -> Iterator[tuple[float, int, float]]:
    for t, v in stream:
        yield (t, idx, v)


def _merge_indexed_tv(
    streams: Sequence[Iterator[tuple[float, float]]],
) -> Iterator[tuple[float, list[tuple[int, float]]]]:
    indexed = [_indexed_tv(stream, idx) for idx, stream in enumerate(streams)]
    merged = merge(*indexed, key=itemgetter(0))
    group_t: float | None = None
    group: list[tuple[int, float]] = []
    for t, idx, v in merged:
        if group_t is None or t != group_t:
            if group_t is not None:
                yield (group_t, group)
            group_t = t
            group = []
        group.append((idx, v))
    if group_t is not None:
        yield (group_t, group)


def iter_plot_rows_cells(
    source: PlotSeriesSource,
    series_ids: Sequence[str],
    include_value_times: bool = True,
) -> Iterator[tuple[CellValue, ...]]:
    """Streaming plot ``rows`` via ``heapq.merge``: O(series_count) RAM, no union list."""
    n_ser = len(series_ids)
    streams = [_series_tv_sorted(source.series.get(sid, ())) for sid in series_ids]
    for idx, (t, pairs) in enumerate(_merge_indexed_tv(streams), start=1):
        vals: list[float | None] = [None] * n_ser
        for series_idx, v in pairs:
            vals[series_idx] = v
        out: list[CellValue] = [idx, t]
        for val in vals:
            out.append(val)
            if include_value_times:
                out.append(t if val is not None else None)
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


def iter_journal_samples(rows: Iterable[RowRecord], sid: str, t0_mono_ns: int) -> Iterator[Sample]:
    """Lazy per-row ``Sample`` iterator (identical arithmetic to ``samples_from_journal_rows``)."""
    for row in rows:
        val = _finite_or_none(row.values.get(sid))
        if val is None:
            continue
        vt = row.value_times_ns.get(sid)
        t_ns = vt if vt is not None else row.t_mono_ns
        yield Sample(t=(t_ns - t0_mono_ns) / 1_000_000.0, value=val, row_id=row.row_id)


def samples_from_journal_rows(
    rows: Sequence[RowRecord], sid: str, t0_mono_ns: int
) -> tuple[Sample, ...]:
    return tuple(iter_journal_samples(rows, sid, t0_mono_ns))


def iter_plot_samples(points: Iterable[tuple[float, float]]) -> Iterator[Sample]:
    for t_s, val in points:
        if math.isfinite(t_s) and math.isfinite(val):
            yield Sample(t=float(t_s) * 1000.0, value=float(val))


def samples_from_plot_points(points: Sequence[tuple[float, float]]) -> tuple[Sample, ...]:
    return tuple(iter_plot_samples(points))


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
    dropped_samples: int | Callable[[], int] = 0,
    total_hint: int = 0,
    sidecar: tuple[str, str] | None = None,
    before_commit: Callable[[], None] | None = None,
) -> ExportSummary:
    """Stream typed rows to CSV atomically with progress, Cancel and formula guard.

    When ``sidecar=(name, text)`` is given, the sidecar file is fully staged in its own
    temp file in the same directory before either temp file is committed. Both commit
    paths re-check ``cancel_check`` and leave pre-existing targets untouched on failure
    or Cancel before commit.
    """
    validate_csv_delimiter(delimiter)
    encoding = "utf-8-sig" if bom else "utf-8"
    count = 0
    atomic = AtomicFile(
        target, protected=protected, expected_suffix=".csv", cancel_check=cancel_check
    )
    side_atomic: AtomicFile | None = None
    side_tmp: Path | None = None
    with ExitStack() as stack:
        tmp = stack.enter_context(atomic)
        if sidecar is not None:
            side_dest = validate_target_path(atomic.target.parent / sidecar[0], protected=protected)
            side_atomic = AtomicFile(side_dest, protected=protected, cancel_check=cancel_check)
            side_tmp = stack.enter_context(side_atomic)
        with open(tmp, "w", encoding=encoding, newline="") as f:
            writer = csv.writer(f, delimiter=delimiter, lineterminator="\r\n")
            writer.writerow([guard_formula_text(h) for h in header])
            for row in rows:
                if count % 256 == 0:
                    check_cancel(cancel_check)
                writer.writerow([csv_cell_text(c) for c in row])
                count += 1
                if count % 256 == 0:
                    hint_total = max(total_hint, count + 1) if total_hint > 0 else count + 1
                    report_progress(progress, count, hint_total)
            f.flush()
        if side_atomic is not None and side_tmp is not None and sidecar is not None:
            with open(side_tmp, "w", encoding="utf-8", newline="") as sf:
                sf.write(sidecar[1])
                sf.flush()
        check_cancel(cancel_check)
        if before_commit is not None:
            before_commit()
        report_progress(progress, count, count)
        if side_atomic is not None:
            side_atomic.commit()
        atomic.commit()
    dest = atomic.target
    dropped_val = dropped_samples() if callable(dropped_samples) else dropped_samples
    return ExportSummary(
        paths=(dest,),
        folder=dest.parent,
        format="csv",
        layout=layout,
        rows_written=count,
        dropped_samples=dropped_val,
    )


@dataclass(slots=True)
class AlignedStreamStats:
    """Counters accumulated lazily while ``aligned`` data rows are streamed."""

    base_count: int = 0
    sample_count: int = 0
    dropped_by: dict[str, int] = field(default_factory=dict[str, int])


@dataclass(frozen=True, slots=True)
class StreamingAlignedRows:
    """Single-sheet streaming ``aligned`` layout with lazy drop/base counters."""

    header: tuple[str, ...]
    series_order: tuple[str, ...]
    base_series: str
    method_requested: str
    method_resolved: str
    max_gap_ms: float
    stats: AlignedStreamStats
    _factory: Callable[[], Iterator[tuple[CellValue, ...]]]

    def iter_rows(self) -> Iterator[tuple[CellValue, ...]]:
        return self._factory()

    @property
    def dropped_by_series(self) -> dict[str, int]:
        return dict(self.stats.dropped_by)

    @property
    def dropped_total(self) -> int:
        return sum(self.stats.dropped_by.values())


_PAIR_T = itemgetter(0)


def _pair_is_finite(s: Sample) -> bool:
    return math.isfinite(s.t) and math.isfinite(s.value)


def _x_pairs(factory: Callable[[], Iterator[Sample]]) -> Iterator[tuple[float, float]]:
    for s in factory():
        if _pair_is_finite(s):
            yield (float(s.t), float(s.value))


def _scan_base_factory(factory: Callable[[], Iterator[Sample]]) -> tuple[bool, int]:
    prev = -math.inf
    mono = True
    count = 0
    for s in factory():
        count += 1
        if not math.isfinite(s.t):
            mono = False
        elif s.t < prev:
            mono = False
        else:
            prev = s.t
    return mono, count


def _scan_x_factory(
    factory: Callable[[], Iterator[Sample]],
) -> tuple[bool, int, float | None, float | None]:
    prev = -math.inf
    mono = True
    count = 0
    first_t: float | None = None
    last_t: float | None = None
    for s in factory():
        count += 1
        if not _pair_is_finite(s):
            continue
        if s.t < prev:
            mono = False
        prev = s.t
        if first_t is None:
            first_t = s.t
        last_t = s.t
    return mono, count, first_t, last_t


def _period_from_monotonic_factory(factory: Callable[[], Iterator[Sample]]) -> float | None:
    """Exact ``estimate_period_ms`` twin for time-sorted series using compact ``array``."""
    ts = array("d")
    prev = math.nan
    for s in factory():
        if not math.isfinite(s.t):
            continue
        t = float(s.t)
        if math.isnan(prev) or t != prev:
            ts.append(t)
            prev = t
    if len(ts) < 2:
        return None
    diffs = array("d")
    for i in range(len(ts) - 1):
        d = ts[i + 1] - ts[i]
        if d > 0.0:
            diffs.append(d)
    if not diffs:
        return None
    ordered = sorted(diffs)
    return float(ordered[len(ordered) // 2])


def _validate_rows_ids_factory(factory: Callable[[], Iterator[Sample]]) -> None:
    for s in factory():
        if s.row_id is None or isinstance(s.row_id, bool):
            raise AlignmentConfigError((missing_row_id_issue(),))


class _TimeAlignCursor:
    """Bounded-lookahead ES 5.5 cursor over sorted X knots for monotonic base times."""

    __slots__ = ("_it", "_buf", "_eof", "first_t", "last_t", "method", "max_gap")

    def __init__(
        self,
        points: Iterator[tuple[float, float]],
        first_t: float | None,
        last_t: float | None,
        method: str,
        max_gap: float,
    ) -> None:
        self._it = points
        self._buf: list[tuple[float, float]] = []
        self._eof = False
        self.first_t = first_t
        self.last_t = last_t
        self.method = method
        self.max_gap = max_gap

    def _pull_more(self, u: float) -> None:
        buf = self._buf
        while not self._eof and (not buf or buf[-1][0] <= u):
            nxt = next(self._it, None)
            if nxt is None:
                self._eof = True
            else:
                buf.append(nxt)

    def lookup(self, u: float, occ: int, base_value_finite: bool) -> float | None:
        if (
            not base_value_finite
            or self.first_t is None
            or self.last_t is None
            or not math.isfinite(u)
            or u < self.first_t
            or u > self.last_t
        ):
            return None
        self._pull_more(u)
        buf = self._buf
        pl = bisect_left(buf, u, key=_PAIR_T)
        pr = bisect_right(buf, u, key=_PAIR_T)
        val, keep_from = self._compute(buf, u, pl, pr, occ)
        if keep_from > 0:
            self._buf = buf[keep_from:]
        return val

    def _compute(
        self, buf: Sequence[tuple[float, float]], u: float, pl: int, pr: int, occ: int
    ) -> tuple[float | None, int]:
        if pr > 0 and buf[pr - 1][0] == u:
            group_len = pr - pl
            k_idx = pl + occ if occ < group_len else (pl if self.method == "nearest" else pr - 1)
            return float(buf[k_idx][1]), pl
        keep_from = bisect_left(buf, buf[pl - 1][0], key=_PAIR_T) if pl > 0 else 0
        if self.method == "linear":
            return self._linear_at(buf, u, pl), keep_from
        if self.method == "hold":
            return self._hold_at(buf, u, pr), keep_from
        return self._nearest_at(buf, u, pl), keep_from

    def _linear_at(self, buf: Sequence[tuple[float, float]], u: float, pl: int) -> float | None:
        if pl <= 0 or pl >= len(buf):
            return None
        t0, x0 = buf[pl - 1]
        t1, x1 = buf[pl]
        span = t1 - t0
        if span > self.max_gap or span <= 0.0:
            return None
        try:
            frac = (u - t0) / span
            val = x0 + (x1 - x0) * frac
        except (OverflowError, ZeroDivisionError, ValueError):
            return None
        lo, hi = min(x0, x1), max(x0, x1)
        val = min(max(val, lo), hi)
        return val if math.isfinite(val) else None

    def _hold_at(self, buf: Sequence[tuple[float, float]], u: float, pr: int) -> float | None:
        i = pr - 1
        if i < 0 or u - buf[i][0] > self.max_gap:
            return None
        return float(buf[i][1])

    def _nearest_at(self, buf: Sequence[tuple[float, float]], u: float, pl: int) -> float | None:
        n = len(buf)
        candidates = [k for k in (pl - 1, pl) if 0 <= k < n]
        if not candidates:
            return None
        best = min(candidates, key=lambda k: (abs(buf[k][0] - u), k))
        best_idx = bisect_left(buf, buf[best][0], key=_PAIR_T)
        dist = abs(buf[best_idx][0] - u)
        if dist > self.max_gap:
            return None
        return float(buf[best_idx][1])


def _row_map_from_factory(
    factory: Callable[[], Iterator[Sample]],
) -> dict[object, tuple[float, float]]:
    out: dict[object, tuple[float, float]] = {}
    for s in factory():
        if s.row_id is None or isinstance(s.row_id, bool):
            continue
        out.setdefault(s.row_id, (float(s.t), float(s.value)))
    return out


def _scan_stream_inputs(
    sample_factory: Callable[[str], Iterator[Sample]], base: str, order: Sequence[str]
) -> tuple[bool, int, int, dict[str, tuple[bool, int, float | None, float | None]]]:
    base_mono, base_count = _scan_base_factory(partial(sample_factory, base))
    x_scans: dict[str, tuple[bool, int, float | None, float | None]] = {}
    all_mono = base_mono
    sample_count = 0
    for sid in order:
        if sid == base:
            sample_count += base_count
            continue
        scan = _scan_x_factory(partial(sample_factory, sid))
        x_scans[sid] = scan
        sample_count += scan[1]
        if not scan[0]:
            all_mono = False
    return all_mono, base_count, sample_count, x_scans


def _iter_time_stream_rows(
    sample_factory: Callable[[str], Iterator[Sample]],
    base: str,
    other_ids: Sequence[str],
    x_scans: Mapping[str, tuple[bool, int, float | None, float | None]],
    method: str,
    max_gap: float,
    stats: AlignedStreamStats,
) -> Iterator[tuple[CellValue, ...]]:
    stats.base_count = 0
    for k in stats.dropped_by:
        stats.dropped_by[k] = 0
    cursors = [
        _TimeAlignCursor(
            _x_pairs(partial(sample_factory, sid)),
            x_scans[sid][2],
            x_scans[sid][3],
            method,
            max_gap,
        )
        for sid in other_ids
    ]
    prev_u: float | None = None
    occ = 0
    for bs in sample_factory(base):
        if prev_u is not None and bs.t == prev_u:
            occ += 1
        else:
            prev_u = bs.t
            occ = 0
        b_fin = math.isfinite(bs.value) and math.isfinite(bs.t)
        out: list[CellValue] = [bs.t / 1000.0, bs.value]
        for sid, cur in zip(other_ids, cursors, strict=True):
            v = cur.lookup(bs.t, occ, b_fin)
            if v is None:
                stats.dropped_by[sid] += 1
            out.append(v)
        out.append(None)
        stats.base_count += 1
        yield tuple(out)


def _iter_rows_stream_by_id(
    sample_factory: Callable[[str], Iterator[Sample]],
    base: str,
    other_ids: Sequence[str],
    stats: AlignedStreamStats,
) -> Iterator[tuple[CellValue, ...]]:
    stats.base_count = 0
    for k in stats.dropped_by:
        stats.dropped_by[k] = 0
    x_maps = [_row_map_from_factory(partial(sample_factory, sid)) for sid in other_ids]
    for bs in sample_factory(base):
        out: list[CellValue] = [bs.t / 1000.0, bs.value]
        skew: float | None = None
        for sid, x_map in zip(other_ids, x_maps, strict=True):
            match = x_map.get(bs.row_id) if bs.row_id is not None else None
            if match is None or not math.isfinite(bs.value) or not math.isfinite(bs.t):
                stats.dropped_by[sid] += 1
                out.append(None)
                continue
            x_t, x_v = match
            if not math.isfinite(x_v):
                stats.dropped_by[sid] += 1
                out.append(None)
                continue
            out.append(float(x_v))
            if math.isfinite(x_t) and math.isfinite(bs.t):
                sk = abs(x_t - bs.t)
                skew = sk if skew is None else max(skew, sk)
        out.append(skew)
        stats.base_count += 1
        yield tuple(out)


def _fallback_aligned_stream(
    sample_factory: Callable[[str], Iterator[Sample]],
    series_ids: Sequence[str],
    base: str,
    order: Sequence[str],
    stats: AlignedStreamStats,
    *,
    method: str,
    max_gap_ms: float | None,
    max_row_skew_ms: float | None,
    same_record_step: bool,
) -> StreamingAlignedRows:
    samples_map = {sid: tuple(sample_factory(sid)) for sid in series_ids}
    ref = build_aligned_table(
        samples_map,
        series_ids,
        base,
        method=method,
        max_gap_ms=max_gap_ms,
        max_row_skew_ms=max_row_skew_ms,
        same_record_step=same_record_step,
    )
    stats.base_count = ref.base_count
    stats.dropped_by = dict(ref.dropped_by_series)
    return StreamingAlignedRows(
        header=ref.header,
        series_order=ref.series_order,
        base_series=ref.base_series,
        method_requested=method,
        method_resolved=ref.method_resolved,
        max_gap_ms=ref.max_gap_ms,
        stats=stats,
        _factory=ref.iter_rows,
    )


def stream_aligned_rows(
    sample_factory: Callable[[str], Iterator[Sample]],
    series_ids: Sequence[str],
    options_base: str,
    *,
    method: str = "auto",
    max_gap_ms: float | None = None,
    max_row_skew_ms: float | None = None,
    same_record_step: bool = False,
) -> StreamingAlignedRows:
    """Streaming ``aligned`` export matching ``build_aligned_table`` row-for-row.

    Monotonic time-sorted inputs stream one base sample at a time through bounded
    per-series lookahead cursors (O(window) RAM, never ``samples_map`` or full column
    tuples). Non-monotonic base or X inputs use an exact ``build_aligned_table``
    fallback for that single table so values and dropped counts always equal batch.
    """
    base = options_base or (series_ids[0] if series_ids else "")
    order = aligned_series_order(list(series_ids), base)
    other_ids = order[1:]
    all_mono, base_count, sample_count, x_scans = _scan_stream_inputs(sample_factory, base, order)
    stats = AlignedStreamStats(
        base_count=base_count,
        sample_count=sample_count,
        dropped_by={sid: 0 for sid in other_ids},
    )
    if not all_mono:
        return _fallback_aligned_stream(
            sample_factory,
            series_ids,
            base,
            order,
            stats,
            method=method,
            max_gap_ms=max_gap_ms,
            max_row_skew_ms=max_row_skew_ms,
            same_record_step=same_record_step,
        )

    periods = (
        [
            p
            for sid in order
            if (p := _period_from_monotonic_factory(partial(sample_factory, sid))) is not None
        ]
        if max_gap_ms is None
        else []
    )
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

    if resolved_method == "rows" and other_ids:
        _validate_rows_ids_factory(partial(sample_factory, base))
        for sid in other_ids:
            _validate_rows_ids_factory(partial(sample_factory, sid))

    factory: Callable[[], Iterator[tuple[CellValue, ...]]]
    if resolved_method == "rows":
        factory = partial(_iter_rows_stream_by_id, sample_factory, base, other_ids, stats)
    else:
        factory = partial(
            _iter_time_stream_rows,
            sample_factory,
            base,
            other_ids,
            x_scans,
            resolved_method,
            resolved_gap,
            stats,
        )
    return StreamingAlignedRows(
        header=("t_s", *order, "row_skew_ms"),
        series_order=tuple(order),
        base_series=base,
        method_requested=method,
        method_resolved=resolved_method,
        max_gap_ms=resolved_gap,
        stats=stats,
        _factory=factory,
    )
