"""CSV and XLSX export orchestration for run journals and live plot buffers (W34).

Pure Python (stdlib + domain + application only; Qt-free and openpyxl-free). The
stdlib-only writer in ``infrastructure/xlsx_writer.py`` is resolved lazily at call
time through a typed protocol so core layers keep zero static infrastructure edges.
All functions perform blocking file I/O on the CALLER thread: UI callers run them
inside a background worker thread (``file_task``/``QThread``).

Standalone ``.xlsx`` Save-As writes one chosen ``.xlsx`` file with NO sidecar
``run.json`` (Q-XLSX-DLG-3); metadata lives on the ``meta`` sheet (``key``/``value``).
Standalone run-source CSV writes ``<name>.csv`` plus ``run.json`` next to it per ES 6.4
(lines 625-630) with the exact W29 ``export_run`` ``run.json`` structure; an existing
``run.json`` in the target folder is replaced only when its ``run_id`` matches the
exported run and it is a regular non-symlink file (otherwise refused with ``ValueError``
before staging). Plot-source CSV without a journal stays a single CSV file (approved
deviation). Both CSV and sidecar are staged fully in temp files before commit. Folder
``Export the run`` writes W29 ``export_run`` files via a temporary staging directory
and moves them into the destination only after Cancel checks (``run.json`` and all
standard bundle files unchanged).

Deterministic ``meta`` keys (in order, ``sanitized_chars`` last and ``dropped_<sid>``
sorted between ``outcome`` and ``sanitized_chars`` when present):
``format``, ``version``, ``xlsx_meta_version``, ``run_id``, ``source``, ``layout``,
``header_json``, ``alignment_method``, ``base_series``, ``method``, ``max_gap_ms``,
``max_row_skew_ms``, ``count_rows``, ``count_samples``, ``count_journal_records``,
``count_dropped``, ``dropped_samples``, ``clean_finished``, ``outcome``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from functools import partial
import importlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Any, Protocol, cast

from protobench.application.export_common import (
    CancelCheck,
    CellValue,
    ExportOptions,
    ExportSummary,
    ProgressCallback,
    check_cancel,
    protected_run_paths,
    report_progress,
    validate_bundle_dest_dir,
    validate_export_file_dir,
    validate_target_path,
)
from protobench.application.export_layouts import (
    LONG_HEADER,
    PlotSeriesSource,
    iter_journal_rows_cells,
    iter_journal_samples,
    iter_plot_long_cells,
    iter_plot_rows_cells,
    iter_plot_samples,
    journal_long_cells,
    ordered_series_ids,
    recording_has_csv_error,
    rows_layout_header,
    stream_aligned_rows,
    StreamingAlignedRows,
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
    MANIFEST_FILENAME,
    RECORDING_FILENAME,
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
        expected_rows: int = 0,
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


def _w29_manifest_dropped(res: JournalReadResult) -> int:
    fin = res.final_record
    if fin is None:
        return 0
    raw = fin.data.get("dropped_samples")
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0


def _build_w29_run_manifest(
    run_root: Path,
    res: JournalReadResult,
    *,
    rows_count: int,
    sample_count: int,
) -> dict[str, Any]:
    """Exact ``export_run`` ``run.json`` structure (``run_journal_recovery.py:1040-1070``)."""
    header = res.header
    assert header is not None
    fin = res.final_record
    manifest_dropped = _w29_manifest_dropped(res)
    last_rec = res.records[-1] if res.records else None
    return {
        "format": JOURNAL_FORMAT,
        "version": JOURNAL_VERSION,
        "run_id": header.run_id,
        "header": header.to_data(),
        "alignment_method": header.alignment_method,
        "dropped_samples": manifest_dropped,
        "counts": {
            "rows": rows_count,
            "samples": sample_count,
            "journal_records": len(res.records),
            "dropped_samples": manifest_dropped,
        },
        "clean_finished": res.is_clean_finished,
        "outcome": fin.data.get("outcome") if fin is not None else None,
        "cleanup": fin.data.get("verdicts") if fin is not None else {},
        "unsafe_roles": fin.data.get("unsafe_roles") if fin is not None else [],
        "recovery": {
            "interrupted": not res.is_clean_finished,
            "last_committed_wall_ns": (
                last_rec.wall_ns if last_rec is not None else header.started_wall_ns
            ),
            "last_committed_run_ns": last_rec.run_ns if last_rec is not None else 0,
            "torn_tail": res.torn_tail,
            "corrupt_lines": res.corrupt_lines,
            "recording_truncated": recording_has_csv_error(run_root / RECORDING_FILENAME),
        },
    }


def _run_json_sidecar_text(
    run_root: Path, res: JournalReadResult, rows_count: int, long_sample_count: int
) -> str:
    meta = _build_w29_run_manifest(
        run_root, res, rows_count=rows_count, sample_count=long_sample_count
    )
    return json.dumps(meta, sort_keys=True, ensure_ascii=True, indent=2) + "\n"


def _check_run_csv_sidecar_target(
    sidecar_path: Path, run_id: str, protected: Iterable[Path | str]
) -> None:
    """Refuse symlink, live journal sibling, or unrelated existing run.json manifests."""
    validate_target_path(sidecar_path, protected=protected)
    if not sidecar_path.exists():
        return
    try:
        with open(sidecar_path, "rb") as f:
            raw = f.read(8 * 1024 * 1024 + 1)
        parsed: Any = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ValueError("refuse existing non-manifest run.json sidecar") from exc
    if not isinstance(parsed, dict) or cast("Mapping[str, Any]", parsed).get("run_id") != run_id:
        raise ValueError("refuse unrelated run.json sidecar in destination folder")


def _stream_dropped_total(s: StreamingAlignedRows) -> int:
    return s.dropped_total


def _stream_extra_dropped(s: StreamingAlignedRows) -> dict[str, CellValue]:
    return {f"dropped_{sid}": n for sid, n in s.dropped_by_series.items()}


def _const_int_getter(v: int) -> Callable[[], int]:
    return lambda: v


def _empty_extra_getter() -> dict[str, CellValue]:
    return {}


def _single_step_rows(rows_tuple: Sequence[Any]) -> bool:
    it = iter(rows_tuple)
    first_row = next(it, None)
    if first_row is None:
        return False
    first_step = first_row.step_id
    return all(row.step_id == first_step for row in it)


def _write_workbook_export(
    target: Path | str,
    *,
    layout: str,
    header: Sequence[str],
    rows: Iterable[Sequence[CellValue]],
    meta_base: MappingMeta,
    dropped_total: int | Callable[[], int],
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
        sheet_cls(layout, counted(), tuple(header), expected_rows),
        sheet_cls("meta", _LazyRows(meta_rows), ("key", "value")),
    ]

    def writer_progress(done: int, _writer_total: int) -> None:
        if progress is not None:
            done_data = min(int(done), counter[0])
            total = expected_rows if expected_rows > 0 else done_data + 1
            if total <= done_data:
                total = done_data + 1
            report_progress(progress, done_data, total)

    outcome = write_fn(
        target,
        sheets,
        progress=writer_progress if progress is not None else None,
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
        dropped_samples=(dropped_total() if callable(dropped_total) else dropped_total),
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
    """Export one run journal in layout ``rows``/``long``/``aligned`` to CSV or XLSX.

    Run CSV also writes ``run.json`` next to the CSV (ES 6.4:625-630); standalone XLSX
    writes only the workbook (Q-XLSX-DLG-3). Both apply W29 cross-run/data_root
    destination containment via ``validate_export_file_dir``.
    """
    opts = (options or ExportOptions()).validated()
    if format not in ("csv", "xlsx"):
        raise ValueError("unsupported data format")
    run_root = _resolve_run_dir(run)
    dr = Path(data_root).resolve() if data_root is not None else run_root.parent
    if data_root is not None and not run_root.is_relative_to(dr):
        raise ValueError("run root outside data root")
    protected = protected_run_paths(run_root)
    suffix = ".csv" if format == "csv" else ".xlsx"
    pre_target = validate_target_path(target, protected=protected, expected_suffix=suffix)
    validate_export_file_dir(run_root, pre_target.parent, dr)

    res, (t0, journal_records) = _read_run(run_root)
    header = res.header
    assert header is not None
    rows_tuple = res.rows()
    series_ids = ordered_series_ids(header, rows_tuple)
    long_sample_count = _count_samples(run_root, res)
    manifest_dropped = _manifest_dropped(res)

    dropped_getter: Callable[[], int] = _const_int_getter(manifest_dropped)
    extra_dropped_getter: Callable[[], dict[str, CellValue]] = _empty_extra_getter
    align_label = header.alignment_method or ""
    base_series = ""
    method_req = opts.method
    gap_val: float | None = opts.max_gap_ms
    skew_limit = opts.max_row_skew_ms
    count_samples = long_sample_count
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
        base_series = opts.base_series or (series_ids[0] if series_ids else "")
        same_rec = opts.same_record_step or _single_step_rows(rows_tuple)
        stream = stream_aligned_rows(
            lambda sid: iter_journal_samples(rows_tuple, sid, t0),
            series_ids,
            base_series,
            method=opts.method,
            max_gap_ms=opts.max_gap_ms,
            max_row_skew_ms=opts.max_row_skew_ms,
            same_record_step=same_rec,
        )
        cols = stream.header
        data_rows = stream.iter_rows()
        align_label = stream.method_resolved
        gap_val = stream.max_gap_ms
        expected_rows = stream.stats.base_count
        count_samples = stream.stats.sample_count
        dropped_getter = partial(_stream_dropped_total, stream)
        extra_dropped_getter = partial(_stream_extra_dropped, stream)

    def base_for_meta() -> dict[str, CellValue]:
        m = _make_meta(
            run_id=header.run_id,
            source="run",
            layout=opts.layout,
            header_json=json.dumps(
                header.to_data(), sort_keys=True, ensure_ascii=True, separators=(",", ":")
            ),
            alignment_method=align_label,
            base_series=base_series,
            method=method_req,
            max_gap_ms=gap_val,
            max_row_skew_ms=skew_limit,
            count_samples=count_samples,
            count_journal_records=count_journal,
            dropped_samples=dropped_getter(),
            clean_finished=res.is_clean_finished,
            outcome=_manifest_outcome(res),
        )
        m.update(extra_dropped_getter())
        return m

    if format == "csv":
        sidecar_path = pre_target.parent / MANIFEST_FILENAME
        sidecar_text = _run_json_sidecar_text(run_root, res, len(rows_tuple), long_sample_count)
        _check_run_csv_sidecar_target(sidecar_path, header.run_id, protected)

        def before_csv_commit() -> None:
            check_cancel(cancel_check)
            _check_run_csv_sidecar_target(sidecar_path, header.run_id, protected)

        return write_csv_rows(
            pre_target,
            cols,
            data_rows,
            delimiter=opts.delimiter,
            bom=opts.bom,
            protected=protected,
            progress=progress,
            cancel_check=cancel_check,
            layout=opts.layout,
            dropped_samples=dropped_getter,
            total_hint=expected_rows,
            sidecar=(MANIFEST_FILENAME, sidecar_text),
            before_commit=before_csv_commit,
        )
    return _write_workbook_export(
        pre_target,
        layout=opts.layout,
        header=cols,
        rows=data_rows,
        meta_base=base_for_meta,
        dropped_total=dropped_getter,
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
    allow_empty: bool = False,
) -> ExportSummary:
    """Export full stored plot buffers to CSV or XLSX.

    By default refuses an empty plot source (no series or zero points) with
    ``ValueError``. A source with zero series is always refused; ``allow_empty=True``
    permits only zero points on a non-empty series list with well-formed headers.
    """
    opts = (options or ExportOptions()).validated()
    if format not in ("csv", "xlsx"):
        raise ValueError("unsupported data format")
    series_ids = source.ordered_ids()
    count_samples = sum(len(source.series.get(sid, ())) for sid in series_ids)
    if not series_ids or (not allow_empty and count_samples == 0):
        raise ValueError("plot export source has no data points")
    run_id = source.title or "plot"
    header_json = json.dumps(
        {"title": source.title, "series": list(series_ids)},
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
    )
    base_dropped = source.dropped_samples
    dropped_getter: Callable[[], int] = _const_int_getter(base_dropped)
    extra_dropped_getter: Callable[[], dict[str, CellValue]] = _empty_extra_getter
    base_series = ""
    method_res = ""
    gap_val = opts.max_gap_ms
    expected_rows = 0

    if opts.layout == "rows":
        cols = rows_layout_header(series_ids, opts.include_value_times)
        data_rows: Iterable[Sequence[CellValue]] = iter_plot_rows_cells(
            source, series_ids, opts.include_value_times
        )
        expected_rows = count_samples
    elif opts.layout == "long":
        cols = LONG_HEADER
        data_rows = iter_plot_long_cells(source, series_ids)
        expected_rows = count_samples
    else:
        base_series = opts.base_series or (series_ids[0] if series_ids else "")
        stream = stream_aligned_rows(
            lambda sid: iter_plot_samples(source.series.get(sid, ())),
            series_ids,
            base_series,
            method=opts.method,
            max_gap_ms=opts.max_gap_ms,
            max_row_skew_ms=opts.max_row_skew_ms,
            same_record_step=opts.same_record_step,
        )
        cols = stream.header
        data_rows = stream.iter_rows()
        method_res = stream.method_resolved
        gap_val = stream.max_gap_ms
        expected_rows = stream.stats.base_count
        dropped_getter = partial(_stream_dropped_total, stream)
        extra_dropped_getter = partial(_stream_extra_dropped, stream)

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
            dropped_samples=dropped_getter(),
            clean_finished=True,
            outcome="plot",
        )
        m.update(extra_dropped_getter())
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
            dropped_samples=dropped_getter,
            total_hint=expected_rows,
        )
    return _write_workbook_export(
        target,
        layout=opts.layout,
        header=cols,
        rows=data_rows,
        meta_base=meta_factory,
        dropped_total=dropped_getter,
        expected_rows=expected_rows,
        protected=protected,
        progress=progress,
        cancel_check=cancel_check,
    )


def _bundle_file_names(layout: str, include_xlsx: bool) -> list[str]:
    names = ["experiment.json", "journal.jsonl", "long.csv", "rows.csv"]
    if include_xlsx:
        names.append(f"{layout}.xlsx")
    names.append(MANIFEST_FILENAME)  # manifest moved last
    return names


def _check_bundle_target_conflicts(final_dest: Path, names: Sequence[str]) -> None:
    if final_dest.exists() and (not final_dest.is_dir() or final_dest.is_symlink()):
        raise ValueError("bundle destination is not a regular directory")
    if not final_dest.is_dir():
        return
    for name in names:
        t = final_dest / name
        if t.exists() or t.is_symlink() or t.is_junction():
            raise ValueError(f"refuse overwriting existing bundle target: {name}")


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
    """ES 6.4 folder export via W29 ``export_run`` staged in a temp sibling dir.

    All bundle files (plus optional ``<layout>.xlsx``) are written into a fresh
    temporary staging directory inside the destination parent, checking
    ``cancel_check`` after ``export_run`` and around the optional workbook write.
    Files are moved into ``dest_dir`` only after Cancel and conflict checks; on Cancel
    or failure staged outputs are removed, pre-existing user files stay byte-identical
    and zero staging directories are left behind (``run.json`` manifest unchanged).
    """
    opts = (options or ExportOptions()).validated()
    run_root = _resolve_run_dir(run)
    if not run_root.is_dir():
        raise FileNotFoundError(str(run_root))
    final_dest = validate_bundle_dest_dir(run_root, dest_dir, data_root)
    names = _bundle_file_names(opts.layout, opts.include_xlsx)
    _check_bundle_target_conflicts(final_dest, names)
    check_cancel(cancel_check)

    final_dest.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(tempfile.mkdtemp(prefix=".bundle_stage.", dir=str(final_dest.parent)))
    moved: list[Path] = []
    try:
        bundle = export_run(
            run,
            data_root=data_root,
            dest_dir=staging_dir,
            delimiter=opts.delimiter,
            bom=opts.bom,
            include_value_times=opts.include_value_times,
            platform=platform,
        )
        check_cancel(cancel_check)
        if opts.include_xlsx:
            export_run_data(
                staging_dir / f"{opts.layout}.xlsx",
                run_root,
                format="xlsx",
                options=opts,
                data_root=data_root,
                progress=progress,
                cancel_check=cancel_check,
            )
        check_cancel(cancel_check)
        _check_bundle_target_conflicts(final_dest, names)
        final_dest.mkdir(parents=True, exist_ok=True)
        if final_dest.is_symlink() or final_dest.resolve() != final_dest:
            raise ValueError("bundle destination symlink refused")
        for name in names:
            check_cancel(cancel_check)
            src = staging_dir / name
            dst = final_dest / name
            if dst.exists() or dst.is_symlink():
                raise ValueError(f"bundle target appeared during commit: {name}")
            os.replace(src, dst)
            moved.append(dst)
    except BaseException:
        for p in reversed(moved):
            p.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)

    result_names = ["rows.csv", "long.csv", MANIFEST_FILENAME, "experiment.json", "journal.jsonl"]
    if opts.include_xlsx:
        result_names.append(f"{opts.layout}.xlsx")
    ordered_paths = tuple(final_dest / name for name in result_names)
    return ExportSummary(
        paths=ordered_paths,
        folder=final_dest,
        format="bundle",
        layout=opts.layout,
        rows_written=bundle.row_count,
        dropped_samples=bundle.dropped_samples,
    )
