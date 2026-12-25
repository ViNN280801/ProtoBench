"""CSV and XLSX export orchestration for run journals and live plot buffers (W34).

Pure Python (stdlib + domain + application only; Qt-free and openpyxl-free). The
stdlib-only writer in ``infrastructure/xlsx_writer.py`` is resolved lazily at call
time through a typed protocol so core layers keep zero static infrastructure edges.
All functions perform blocking file I/O on the CALLER thread: UI callers run them
inside a background worker thread (``file_task``/``QThread``).

Standalone Save-As writes exactly one chosen ``.xlsx`` (or ``.csv``) file with NO
sidecar ``run.json`` (Q-XLSX-DLG-3); XLSX metadata lives on the ``meta`` sheet whose
first two columns are ``key`` and ``value``. Folder ``Export the run`` delegates to
W29 ``export_run`` unchanged (ES 6.4 files and ``run.json``) and optionally adds a
``<layout>.xlsx`` workbook with its own ``meta`` sheet.

Deterministic ``meta`` keys (in order, ``sanitized_chars`` last and ``dropped_<sid>``
sorted between ``outcome`` and ``sanitized_chars`` when present):
``format``, ``version``, ``xlsx_meta_version``, ``run_id``, ``source``, ``layout``,
``header_json``, ``alignment_method``, ``base_series``, ``method``, ``max_gap_ms``,
``max_row_skew_ms``, ``count_rows``, ``count_samples``, ``count_journal_records``,
``count_dropped``, ``dropped_samples``, ``clean_finished``, ``outcome``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
import importlib
import json
from pathlib import Path
import sys
from typing import Protocol, cast

from protobench.application.export_common import (
    CancelCheck,
    CellValue,
    ExportOptions,
    ExportSummary,
    ProgressCallback,
    check_cancel,
    protected_run_paths,
    report_progress,
)
from protobench.application.export_layouts import (
    LONG_HEADER,
    PlotSeriesSource,
    build_aligned_table,
    iter_journal_rows_cells,
    iter_plot_long_cells,
    iter_plot_rows_cells,
    journal_long_cells,
    ordered_series_ids,
    rows_layout_header,
    samples_from_journal_rows,
    samples_from_plot_points,
    write_csv_rows,
)
from protobench.application.run_journal_recovery import (
    JournalReadResult,
    RunSummary,
    export_run,
    read_journal,
)
from protobench.domain.program.journal import (
    JOURNAL_FILENAME,
    JOURNAL_FORMAT,
    JOURNAL_VERSION,
)

XLSX_META_VERSION = 1

META_FIXED_KEYS: tuple[str, ...] = (
    "format",
    "version",
    "xlsx_meta_version",
    "run_id",
    "source",
    "layout",
    "header_json",
    "alignment_method",
    "base_series",
    "method",
    "max_gap_ms",
    "max_row_skew_ms",
    "count_rows",
    "count_samples",
    "count_journal_records",
    "count_dropped",
    "dropped_samples",
    "clean_finished",
    "outcome",
)


type MappingMeta = Callable[[], dict[str, CellValue]]


class _SheetFactory(Protocol):
    def __call__(
        self,
        name: str,
        rows: Iterable[Sequence[CellValue]],
        header: Sequence[str] = (),
    ) -> object: ...


class _WriteOutcome(Protocol):
    @property
    def path(self) -> Path: ...

    @property
    def sanitized_chars(self) -> int: ...


class _WriteXlsxFn(Protocol):
    def __call__(
        self,
        target: Path | str,
        sheets: Sequence[object],
        *,
        progress: ProgressCallback | None = None,
        cancel_check: CancelCheck | None = None,
        protected: Iterable[Path | str] = (),
    ) -> _WriteOutcome: ...


class _LazyRows:
    """Iterable evaluated after the data sheet has been streamed to spool."""

    def __init__(self, factory: Callable[[], Sequence[Sequence[CellValue]]]) -> None:
        self._factory = factory

    def __iter__(self) -> Iterator[Sequence[CellValue]]:
        return iter(self._factory())


def _writer_api() -> tuple[_SheetFactory, _WriteXlsxFn]:
    mod = importlib.import_module("protobench.infrastructure.xlsx_writer")
    sheet_cls = cast("_SheetFactory", mod.SheetSpec)
    write_fn = cast("_WriteXlsxFn", mod.write_xlsx)
    return sheet_cls, write_fn


def _cancel_bridge(cancel_check: CancelCheck | None) -> CancelCheck | None:
    if cancel_check is None:
        return None

    def check() -> bool:
        check_cancel(cancel_check)
        return False

    return check


def _resolve_run_dir(run: RunSummary | Path | str) -> Path:
    if isinstance(run, RunSummary):
        return run.folder.resolve()
    return Path(run).resolve()


def _read_run(run_dir: Path) -> tuple[JournalReadResult, tuple[int, int]]:
    journal = run_dir / JOURNAL_FILENAME
    if journal.is_symlink() or not journal.is_file():
        raise ValueError("journal file missing or symlink")
    res = read_journal(journal)
    if res.header is None:
        raise ValueError("journal header missing")
    return res, (res.header.t0_mono_ns, len(res.records))


def _manifest_dropped(res: JournalReadResult) -> int:
    fin = res.final_record
    if fin is None:
        return 0
    raw = fin.data.get("dropped_samples")
    return raw if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0 else 0


def _manifest_outcome(res: JournalReadResult) -> CellValue:
    fin = res.final_record
    if fin is None:
        return None
    raw = fin.data.get("outcome")
    return raw if isinstance(raw, str) else None


def _count_samples(run_root: Path, res: JournalReadResult) -> int:
    return sum(1 for _ in journal_long_cells(run_root, res))


def _write_workbook_export(
    target: Path | str,
    *,
    layout: str,
    header: Sequence[str],
    rows: Iterable[Sequence[CellValue]],
    meta_base: MappingMeta,
    dropped_total: int,
    expected_rows: int,
    protected: Iterable[Path | str],
    progress: ProgressCallback | None,
    cancel_check: CancelCheck | None,
) -> ExportSummary:
    sheet_cls, write_fn = _writer_api()
    counter = [0]

    def counted() -> Iterator[Sequence[CellValue]]:
        for row in rows:
            counter[0] += 1
            yield row

    def meta_rows() -> Sequence[Sequence[CellValue]]:
        values = dict(meta_base())
        values["count_rows"] = counter[0]
        ordered_keys = list(META_FIXED_KEYS) + sorted(
            k for k in values if k.startswith("dropped_") and k not in META_FIXED_KEYS
        )
        return [(k, values.get(k)) for k in ordered_keys]

    sheets = [
        sheet_cls(layout, counted(), tuple(header)),
        sheet_cls("meta", _LazyRows(meta_rows), ("key", "value")),
    ]

    def writer_progress(done: int, _writer_total: int) -> None:
        if progress is not None:
            done_data = min(int(done), counter[0])
            total = expected_rows if expected_rows > 0 else 0
            report_progress(progress, done_data, total)

    outcome = write_fn(
        target,
        sheets,
        progress=None if expected_rows <= 0 else writer_progress,
        cancel_check=_cancel_bridge(cancel_check),
        protected=protected,
    )
    if progress is not None:
        report_progress(progress, counter[0], counter[0])
    return ExportSummary(
        paths=(outcome.path,),
        folder=outcome.path.parent,
        format="xlsx",
        layout=layout,
        rows_written=counter[0],
        dropped_samples=dropped_total,
        sanitized_chars=outcome.sanitized_chars,
    )


def export_run_data(
    target: Path | str,
    run: RunSummary | Path | str,
    *,
    format: str = "xlsx",
    options: ExportOptions | None = None,
    data_root: Path | None = None,
    progress: ProgressCallback | None = None,
    cancel_check: CancelCheck | None = None,
) -> ExportSummary:
    """Export one run journal in layout ``rows``/``long``/``aligned`` to CSV or XLSX."""
    opts = (options or ExportOptions()).validated()
    if format not in ("csv", "xlsx"):
        raise ValueError("unsupported data format")
    run_root = _resolve_run_dir(run)
    if data_root is not None and not run_root.is_relative_to(Path(data_root).resolve()):
        raise ValueError("run root outside data root")
    res, (t0, journal_records) = _read_run(run_root)
    header = res.header
    assert header is not None
    rows_tuple = res.rows()
    series_ids = ordered_series_ids(header, rows_tuple)
    protected = protected_run_paths(run_root)

    dropped = _manifest_dropped(res)
    clean_finished = res.is_clean_finished
    outcome_val = _manifest_outcome(res)
    header_json = json.dumps(
        header.to_data(), sort_keys=True, ensure_ascii=True, separators=(",", ":")
    )
    align_label = header.alignment_method or ""
    base_series = ""
    method_req = opts.method
    gap_val: float | None = opts.max_gap_ms
    skew_limit = opts.max_row_skew_ms
    extra_dropped: dict[str, CellValue] = {}
    count_samples = _count_samples(run_root, res)
    count_journal = journal_records
    expected_rows = 0

    if opts.layout == "rows":
        cols = rows_layout_header(series_ids, opts.include_value_times)
        data_rows: Iterable[Sequence[CellValue]] = iter_journal_rows_cells(
            rows_tuple, series_ids, t0, opts.include_value_times
        )
        expected_rows = len(rows_tuple)
    elif opts.layout == "long":
        cols = LONG_HEADER
        data_rows = journal_long_cells(run_root, res)
        expected_rows = count_samples
    else:
        samples_map = {sid: samples_from_journal_rows(rows_tuple, sid, t0) for sid in series_ids}
        base_series = opts.base_series or (series_ids[0] if series_ids else "")
        same_rec = opts.same_record_step or (
            bool(rows_tuple) and len({r.step_id for r in rows_tuple}) == 1
        )
        table = build_aligned_table(
            samples_map,
            series_ids,
            base_series,
            method=opts.method,
            max_gap_ms=opts.max_gap_ms,
            max_row_skew_ms=opts.max_row_skew_ms,
            same_record_step=same_rec,
        )
        cols = table.header
        data_rows = table.iter_rows()
        align_label = table.method_resolved
        gap_val = table.max_gap_ms
        dropped = table.dropped_total
        extra_dropped = {f"dropped_{sid}": n for sid, n in table.dropped_by_series.items()}
        count_samples = sum(len(v) for v in samples_map.values())
        expected_rows = table.base_count

    def base_for_meta() -> dict[str, CellValue]:
        m = _make_meta(
            run_id=header.run_id,
            source="run",
            layout=opts.layout,
            header_json=header_json,
            alignment_method=align_label,
            base_series=base_series,
            method=method_req,
            max_gap_ms=gap_val,
            max_row_skew_ms=skew_limit,
            count_samples=count_samples,
            count_journal_records=count_journal,
            dropped_samples=dropped,
            clean_finished=clean_finished,
            outcome=outcome_val,
        )
        m.update(extra_dropped)
        return m

    if format == "csv":
        return write_csv_rows(
            target,
            cols,
            data_rows,
            delimiter=opts.delimiter,
            bom=opts.bom,
            protected=protected,
            progress=progress,
            cancel_check=cancel_check,
            layout=opts.layout,
            dropped_samples=dropped,
            total_hint=expected_rows,
        )
    return _write_workbook_export(
        target,
        layout=opts.layout,
        header=cols,
        rows=data_rows,
        meta_base=base_for_meta,
        dropped_total=dropped,
        expected_rows=expected_rows,
        protected=protected,
        progress=progress,
        cancel_check=cancel_check,
    )


def _make_meta(
    *,
    run_id: str,
    source: str,
    layout: str,
    header_json: str,
    alignment_method: str,
    base_series: str,
    method: str,
    max_gap_ms: float | None,
    max_row_skew_ms: float | None,
    count_samples: int,
    count_journal_records: int,
    dropped_samples: int,
    clean_finished: bool,
    outcome: CellValue,
) -> dict[str, CellValue]:
    return {
        "format": JOURNAL_FORMAT if source == "run" else "protobench-plot-export",
        "version": JOURNAL_VERSION if source == "run" else XLSX_META_VERSION,
        "xlsx_meta_version": XLSX_META_VERSION,
        "run_id": run_id,
        "source": source,
        "layout": layout,
        "header_json": header_json,
        "alignment_method": alignment_method,
        "base_series": base_series,
        "method": method,
        "max_gap_ms": max_gap_ms,
        "max_row_skew_ms": max_row_skew_ms,
        "count_rows": 0,
        "count_samples": count_samples,
        "count_journal_records": count_journal_records,
        "count_dropped": dropped_samples,
        "dropped_samples": dropped_samples,
        "clean_finished": clean_finished,
        "outcome": outcome,
    }


def export_plot_data(
    target: Path | str,
    source: PlotSeriesSource,
    *,
    format: str = "csv",
    options: ExportOptions | None = None,
    protected: Iterable[Path | str] = (),
    progress: ProgressCallback | None = None,
    cancel_check: CancelCheck | None = None,
) -> ExportSummary:
    """Export full stored plot buffers (never screen-decimated view) to CSV or XLSX."""
    opts = (options or ExportOptions()).validated()
    if format not in ("csv", "xlsx"):
        raise ValueError("unsupported data format")
    series_ids = source.ordered_ids()
    count_samples = sum(len(source.series.get(sid, ())) for sid in series_ids)
    run_id = source.title or "plot"
    header_json = json.dumps(
        {"title": source.title, "series": list(series_ids)},
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
    )
    dropped = source.dropped_samples
    base_series = ""
    method_res = ""
    gap_val = opts.max_gap_ms
    extra_dropped: dict[str, CellValue] = {}

    expected_rows = 0
    if opts.layout == "rows":
        cols = rows_layout_header(series_ids, opts.include_value_times)
        data_rows: Iterable[Sequence[CellValue]] = iter_plot_rows_cells(
            source, series_ids, opts.include_value_times
        )
    elif opts.layout == "long":
        cols = LONG_HEADER
        data_rows = iter_plot_long_cells(source, series_ids)
        expected_rows = count_samples
    else:
        samples_map = {
            sid: samples_from_plot_points(source.series.get(sid, ())) for sid in series_ids
        }
        base_series = opts.base_series or (series_ids[0] if series_ids else "")
        table = build_aligned_table(
            samples_map,
            series_ids,
            base_series,
            method=opts.method,
            max_gap_ms=opts.max_gap_ms,
            max_row_skew_ms=opts.max_row_skew_ms,
            same_record_step=opts.same_record_step,
        )
        cols = table.header
        data_rows = table.iter_rows()
        method_res = table.method_resolved
        gap_val = table.max_gap_ms
        dropped = table.dropped_total
        extra_dropped = {f"dropped_{sid}": n for sid, n in table.dropped_by_series.items()}
        expected_rows = table.base_count

    def meta_factory() -> dict[str, CellValue]:
        m = _make_meta(
            run_id=run_id,
            source="plot",
            layout=opts.layout,
            header_json=header_json,
            alignment_method=method_res or "none",
            base_series=base_series,
            method=opts.method,
            max_gap_ms=gap_val,
            max_row_skew_ms=opts.max_row_skew_ms,
            count_samples=count_samples,
            count_journal_records=0,
            dropped_samples=dropped,
            clean_finished=True,
            outcome="plot",
        )
        m.update(extra_dropped)
        return m

    if format == "csv":
        return write_csv_rows(
            target,
            cols,
            data_rows,
            delimiter=opts.delimiter,
            bom=opts.bom,
            protected=protected,
            progress=progress,
            cancel_check=cancel_check,
            layout=opts.layout,
            dropped_samples=dropped,
            total_hint=expected_rows,
        )
    return _write_workbook_export(
        target,
        layout=opts.layout,
        header=cols,
        rows=data_rows,
        meta_base=meta_factory,
        dropped_total=dropped,
        expected_rows=expected_rows,
        protected=protected,
        progress=progress,
        cancel_check=cancel_check,
    )


def export_run_bundle(
    run: RunSummary | Path | str,
    *,
    dest_dir: Path | None = None,
    data_root: Path | None = None,
    options: ExportOptions | None = None,
    progress: ProgressCallback | None = None,
    cancel_check: CancelCheck | None = None,
    platform: str = sys.platform,
) -> ExportSummary:
    """ES 6.4 folder export via W29 ``export_run`` plus optional ``<layout>.xlsx``.

    ``run.json`` and all standard folder files are written by ``export_run`` unchanged;
    the optional workbook carries its own ``meta`` sheet (Q-XLSX-DLG-3).
    """
    opts = (options or ExportOptions()).validated()
    bundle = export_run(
        run,
        data_root=data_root,
        dest_dir=dest_dir,
        delimiter=opts.delimiter,
        bom=opts.bom,
        include_value_times=opts.include_value_times,
        platform=platform,
    )
    check_cancel(cancel_check)
    paths: list[Path] = [
        bundle.rows_csv,
        bundle.long_csv,
        bundle.run_json,
        bundle.experiment_json,
        bundle.journal_jsonl,
    ]
    if opts.include_xlsx:
        xlsx_target = bundle.folder / f"{opts.layout}.xlsx"
        xlsx_summary = export_run_data(
            xlsx_target,
            bundle.folder,
            format="xlsx",
            options=opts,
            progress=progress,
            cancel_check=cancel_check,
        )
        paths.extend(xlsx_summary.paths)
    return ExportSummary(
        paths=tuple(paths),
        folder=bundle.folder,
        format="bundle",
        layout=opts.layout,
        rows_written=bundle.row_count,
        dropped_samples=bundle.dropped_samples,
    )
