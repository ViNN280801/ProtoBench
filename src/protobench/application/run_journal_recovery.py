"""Journal reader, restart recovery scanner and ES 6.4 run export (W29, ES 6.3/6.4, T13).

Hostile-input bounds (AD/ES robustness and quality gates):
- ``read_journal`` never raises on malformed file content. Each line is read with a hard
  byte cap (``max_line_bytes`` default 4 MiB) and total bytes read from disk never exceed
  ``max_read_bytes`` (default 512 MiB). Strict per-line JSON (no NaN/Infinity constants),
  envelope version/type/field-count checks and CRC32 checksum catch both mid-line edits
  and partial tail writes deterministically.
- Only newline-terminated records count. A final incomplete or checksum-bad line at EOF
  is a torn tail: it is ignored with a warning ``Issue`` and ``last_valid_offset`` stays
  at the end of the last verified record. Corruption in the middle is reported as a typed
  ``journal.recovery.corrupt_line`` Issue and either skipped (default, bounded by
  ``max_corrupt_records``) or stops reading (``damage_policy="stop"``). Stored ``issues``
  are capped at ``max_issues`` (``total_issues`` always counts every finding).
- ``RecoveryScanner`` skips symlinks/junctions and verifies resolved containment inside
  ``data_root`` so hostile folders can never redirect reads or deletion outside root.
- ``export_run`` writes ES 6.4 files (``rows.csv``, ``long.csv``, ``run.json``,
  ``experiment.json``) plus ``journal.jsonl`` (verified byte prefix up to
  ``last_valid_offset``) into a separate export folder using atomic ``os.replace``.
"""

from __future__ import annotations

import csv
import json
import math
import os
import sys
import tempfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, TextIO, cast

from protobench.application.run_journal import atomic_write_bytes, fsync_directory
from protobench.domain.validation import Issue, Level, issue
from protobench.domain.program.journal import (
    EXPORT_DIRNAME,
    EXPERIMENT_FILENAME,
    JOURNAL_FILENAME,
    JOURNAL_FORMAT,
    JOURNAL_VERSION,
    LONG_CSV_HEADER,
    MANIFEST_FILENAME,
    MAX_CORRUPT_RECORDS,
    MAX_JOURNAL_READ_BYTES,
    MAX_LINE_BYTES,
    MAX_MANIFEST_BYTES,
    MAX_RECORDED_ISSUES,
    RECORDING_FILENAME,
    JournalHeader,
    JournalLineError,
    JournalRecord,
    RowRecord,
    RunStatusClass,
    classify_run_status,
    decode_record_line,
    format_csv_number,
    format_csv_seconds,
    is_valid_run_id,
    render_csv_row,
    resolve_run_dir,
    rows_csv_header,
    safe_csv_text,
    validate_csv_delimiter,
)

__all__ = [
    "ExportBundle",
    "JournalReadResult",
    "RecoveryReport",
    "RecoveryScanner",
    "RunSummary",
    "export_run",
    "read_journal",
]


def _map(obj: object) -> dict[str, object] | None:
    if not isinstance(obj, dict):
        return None
    return cast("dict[str, object]", obj)


def _strict_int(obj: object) -> int | None:
    return obj if isinstance(obj, int) and not isinstance(obj, bool) else None


def _reject_constant(_token: str) -> object:
    raise ValueError("non-finite constant")


@dataclass(frozen=True, slots=True)
class JournalReadResult:
    path: Path
    header: JournalHeader | None
    records: tuple[JournalRecord, ...]
    issues: tuple[Issue, ...]
    total_issues: int
    file_size: int
    last_valid_offset: int
    torn_tail: bool
    corrupt_lines: int
    stopped_early: bool

    @property
    def final_record(self) -> JournalRecord | None:
        if self.records and self.records[-1].type == "final":
            return self.records[-1]
        return None

    @property
    def is_clean_finished(self) -> bool:
        return self.header is not None and self.final_record is not None

    def rows(self) -> tuple[RowRecord, ...]:
        out: list[RowRecord] = []
        for rec in self.records:
            if rec.type == "row":
                row = RowRecord.from_data(rec.data)
                if row is not None:
                    out.append(row)
        return tuple(out)

    def samples(self) -> tuple[JournalRecord, ...]:
        return tuple(r for r in self.records if r.type == "sample")


class _IssueCollector:
    def __init__(self, max_issues: int) -> None:
        self.max_issues = max(0, max_issues)
        self.items: list[Issue] = []
        self.total = 0

    def add(self, code: str, *, level: Level = Level.ERROR, **args: object) -> None:
        self.total += 1
        if len(self.items) < self.max_issues:
            args_tuple = tuple(sorted((k, str(v)) for k, v in args.items()))
            self.items.append(Issue(code, args_tuple, level))


def _read_capped_manifest(
    path: Path, max_bytes: int = MAX_MANIFEST_BYTES
) -> tuple[dict[str, object] | None, bool]:
    if path.is_symlink() or not path.is_file():
        return None, path.exists() or path.is_symlink()
    try:
        with open(path, "rb") as handle:
            raw = handle.read(max_bytes + 1)
    except OSError:
        return None, True
    if len(raw) > max_bytes:
        return None, True
    try:
        parsed: object = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError, OverflowError):
        return None, True
    d = _map(parsed)
    if d is None or d.get("format") != JOURNAL_FORMAT:
        return None, True
    return d, False


def _skip_rest_of_line(f: BinaryIO, budget_left: int) -> int:
    total = 0
    limit = max(0, budget_left)
    while limit > 0:
        b = f.readline(min(65536, limit))
        if not b:
            return total
        total += len(b)
        limit -= len(b)
        if b.endswith(b"\n"):
            return total
    return total


def _peek_eof(f: BinaryIO) -> bool:
    pos = f.tell()
    one = f.read(1)
    f.seek(pos)
    return one == b""


class _JournalParser:
    """Incremental per-line decision state for ``read_journal`` (no I/O itself)."""

    def __init__(
        self, max_line_bytes: int, max_corrupt: int, policy: str, issues: _IssueCollector
    ) -> None:
        self.max_line_bytes = max_line_bytes
        self.max_corrupt = max_corrupt
        self.policy = policy
        self.issues = issues
        self.header: JournalHeader | None = None
        self.records: list[JournalRecord] = []
        self.torn_tail = False
        self.corrupt_lines = 0
        self.stopped_early = False
        self.last_valid_offset = 0
        self.last_seq = -1
        self.header_seen = False
        self.skip_seq_once = False

    def _stop_damage(self, line_no: int) -> bool:
        self.stopped_early = True
        self.issues.add("journal.recovery.damage_limit", line=line_no)
        return True

    def on_oversize(self, line_no: int, offset: int) -> bool:
        self.corrupt_lines += 1
        self.issues.add("journal.recovery.line_too_large", line=line_no, limit=self.max_line_bytes)
        if self.corrupt_lines > self.max_corrupt:
            return self._stop_damage(line_no)
        if self.policy == "stop":
            return self._plain_stop()
        self.skip_seq_once = True
        return False

    def _plain_stop(self) -> bool:
        self.stopped_early = True
        return True

    def on_torn(self, length: int) -> None:
        self.torn_tail = True
        self.issues.add("journal.recovery.torn_tail", level=Level.WARNING, bytes=length)

    def on_bad_line(self, chunk_len: int, line_no: int, line_offset: int, at_eof: bool) -> bool:
        if at_eof:
            self.on_torn(chunk_len)
            return False
        self.corrupt_lines += 1
        self.issues.add("journal.recovery.corrupt_line", line=line_no, offset=line_offset)
        if self.policy == "stop":
            return self._plain_stop()
        if self.corrupt_lines > self.max_corrupt:
            return self._stop_damage(line_no)
        self.skip_seq_once = True
        return False

    def on_record(self, rec: JournalRecord, line_no: int, line_offset: int, offset: int) -> bool:
        if not self.header_seen:
            self.header_seen = True
            h = JournalHeader.from_data(rec.data) if rec.type == "header" else None
            if h is None or rec.seq != 0:
                self.issues.add("journal.recovery.bad_header")
                return False
            self.header = h
            self.last_seq = 0
            self.last_valid_offset = offset
            return False
        if rec.type == "header":
            self.corrupt_lines += 1
            self.issues.add("journal.recovery.corrupt_line", line=line_no, offset=line_offset)
            if self.policy == "stop":
                return self._plain_stop()
            if self.corrupt_lines > self.max_corrupt:
                return self._stop_damage(line_no)
            self.skip_seq_once = True
            return False
        if rec.seq != self.last_seq + 1 and not self.skip_seq_once and self.header is not None:
            self.issues.add(
                "journal.recovery.seq_gap", line=line_no, expected=self.last_seq + 1, actual=rec.seq
            )
        self.last_seq = rec.seq
        self.skip_seq_once = False
        self.records.append(rec)
        self.last_valid_offset = offset
        return False


def _handle_chunk(
    st: _JournalParser,
    f: BinaryIO,
    chunk: bytes,
    line_no: int,
    line_offset: int,
    offset: int,
    bytes_read: int,
    max_read_bytes: int,
) -> tuple[int, int, bool]:
    """Process one raw chunk; returns ``(bytes_read, offset, stop_loop)``."""
    offset += len(chunk)
    bytes_read += len(chunk)
    if len(chunk) > st.max_line_bytes:
        if st.on_oversize(line_no, line_offset):
            return bytes_read, offset, True
        skipped = _skip_rest_of_line(f, max_read_bytes - bytes_read)
        return bytes_read + skipped, offset + skipped, False
    if not chunk.endswith(b"\n"):
        if _peek_eof(f):
            st.on_torn(len(chunk))
            return bytes_read, offset, True
        st.stopped_early = True
        st.issues.add("journal.recovery.truncated_file", limit=max_read_bytes, offset=offset)
        return bytes_read, offset, True
    try:
        rec = decode_record_line(chunk, max_line_bytes=st.max_line_bytes, check_newline=True)
    except JournalLineError:
        stop = st.on_bad_line(len(chunk), line_no, line_offset, _peek_eof(f))
        return bytes_read, offset, stop or st.torn_tail
    stop = st.on_record(rec, line_no, line_offset, offset)
    return bytes_read, offset, stop


def read_journal(
    path: Path,
    *,
    max_line_bytes: int = MAX_LINE_BYTES,
    max_corrupt_records: int = MAX_CORRUPT_RECORDS,
    max_read_bytes: int = MAX_JOURNAL_READ_BYTES,
    damage_policy: str = "skip",
    max_issues: int = MAX_RECORDED_ISSUES,
) -> JournalReadResult:
    """Parse journal up to last complete verified record without raising on bad content."""
    if damage_policy not in ("skip", "stop"):
        raise ValueError("damage_policy must be 'skip' or 'stop'")
    if max_line_bytes < 128 or max_corrupt_records < 0 or max_read_bytes < 1:
        raise ValueError("journal read bounds out of range")
    p = Path(path)
    issues = _IssueCollector(max_issues)
    st = _JournalParser(max_line_bytes, max_corrupt_records, damage_policy, issues)
    offset = 0
    bytes_read = 0
    line_no = 0
    file_size = 0

    with open(p, "rb") as f:
        file_size = os.fstat(f.fileno()).st_size
        while bytes_read < max_read_bytes:
            remaining_budget = max_read_bytes - bytes_read
            chunk = f.readline(min(max_line_bytes + 1, remaining_budget))
            if not chunk:
                break
            line_no += 1
            bytes_read, offset, stop = _handle_chunk(
                st, f, chunk, line_no, offset, offset, bytes_read, max_read_bytes
            )
            if stop:
                break
        if bytes_read >= max_read_bytes and not st.stopped_early and not st.torn_tail:
            if not _peek_eof(f):
                st.stopped_early = True
                issues.add("journal.recovery.truncated_file", limit=max_read_bytes, offset=offset)

    return JournalReadResult(
        path=p,
        header=st.header,
        records=tuple(st.records),
        issues=tuple(issues.items),
        total_issues=issues.total,
        file_size=file_size,
        last_valid_offset=st.last_valid_offset,
        torn_tail=st.torn_tail,
        corrupt_lines=st.corrupt_lines,
        stopped_early=st.stopped_early,
    )


@dataclass(frozen=True, slots=True)
class RunSummary:
    run_id: str
    folder: Path
    status: RunStatusClass
    header: JournalHeader | None
    manifest: Mapping[str, object] | None
    manifest_state: str | None
    records_count: int
    last_wall_ns: int
    last_run_ns: int
    started_wall_ns: int
    outcome: str | None
    torn_tail: bool
    corrupt_lines: int
    journal_path: Path
    issues: tuple[Issue, ...] = ()


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    runs: tuple[RunSummary, ...]
    issues: tuple[Issue, ...] = ()


def _summary_from_folder(
    entry: Path,
    root: Path,
    *,
    max_line_bytes: int,
    max_read_bytes: int,
    max_corrupt_records: int,
) -> tuple[RunSummary | None, tuple[Issue, ...]]:
    extra_issues: list[Issue] = []
    run_id = entry.name
    if entry.is_symlink() or entry.is_junction():
        if is_valid_run_id(run_id):
            extra_issues.append(
                issue("journal.retention.unsafe_path", level=Level.WARNING, entry=str(entry))
            )
        return None, tuple(extra_issues)
    if not entry.is_dir():
        return None, ()
    try:
        resolved = entry.resolve()
    except OSError:
        return None, (
            issue("journal.retention.unsafe_path", level=Level.WARNING, entry=str(entry)),
        )
    if resolved.parent != root or resolved.name != run_id:
        return None, (
            issue("journal.retention.unsafe_path", level=Level.WARNING, entry=str(entry)),
        )
    journal_path = entry / JOURNAL_FILENAME
    manifest_path = entry / MANIFEST_FILENAME
    if not journal_path.exists() and not manifest_path.exists():
        return None, ()
    manifest, manifest_bad = _read_capped_manifest(manifest_path)
    if manifest_bad:
        extra_issues.append(issue("journal.recovery.manifest_invalid", level=Level.WARNING))
    m_state_raw = manifest.get("state") if manifest is not None else None
    manifest_state = m_state_raw if isinstance(m_state_raw, str) else None

    if journal_path.is_symlink() or (journal_path.exists() and not journal_path.is_file()):
        extra_issues.append(
            issue("journal.retention.unsafe_path", level=Level.WARNING, entry=str(journal_path))
        )
        m_wall = _strict_int(manifest.get("started_wall_ns")) if manifest else None
        started = m_wall if m_wall is not None else 0
        return (
            RunSummary(
                run_id,
                entry,
                RunStatusClass.UNREADABLE,
                None,
                manifest,
                manifest_state,
                0,
                started,
                0,
                started,
                None,
                False,
                0,
                journal_path,
                tuple(extra_issues),
            ),
            (),
        )
    if not journal_path.exists():
        m_wall = _strict_int(manifest.get("started_wall_ns")) if manifest else None
        started = m_wall if m_wall is not None else 0
        extra_issues.append(issue("journal.recovery.bad_header"))
        return (
            RunSummary(
                run_id,
                entry,
                RunStatusClass.UNREADABLE,
                None,
                manifest,
                manifest_state,
                0,
                started,
                0,
                started,
                None,
                False,
                0,
                journal_path,
                tuple(extra_issues),
            ),
            (),
        )

    res = read_journal(
        journal_path,
        max_line_bytes=max_line_bytes,
        max_corrupt_records=max_corrupt_records,
        max_read_bytes=max_read_bytes,
    )
    header = res.header
    m_wall = _strict_int(manifest.get("started_wall_ns")) if manifest else None
    started = (
        header.started_wall_ns if header is not None else (m_wall if m_wall is not None else 0)
    )
    last_wall = (
        res.records[-1].wall_ns if res.records else (header.started_wall_ns if header else started)
    )
    last_run = res.records[-1].run_ns if res.records else 0
    outcome: str | None = None
    fin = res.final_record
    if fin is not None:
        o = fin.data.get("outcome")
        outcome = o if isinstance(o, str) else None
    all_issues = list(res.issues) + extra_issues
    mismatch = header is not None and header.run_id != run_id
    if mismatch:
        all_issues.append(issue("journal.recovery.bad_header", level=Level.WARNING))
        header_for_status = None
    else:
        header_for_status = header
    status = classify_run_status(
        res.is_clean_finished, header_for_status is not None, manifest_state
    )
    summary = RunSummary(
        run_id=run_id,
        folder=entry,
        status=status,
        header=header,
        manifest=manifest,
        manifest_state=manifest_state,
        records_count=len(res.records),
        last_wall_ns=last_wall,
        last_run_ns=last_run,
        started_wall_ns=started,
        outcome=outcome if status is RunStatusClass.CLEAN else None,
        torn_tail=res.torn_tail,
        corrupt_lines=res.corrupt_lines,
        journal_path=journal_path,
        issues=tuple(all_issues),
    )
    return summary, ()


class RecoveryScanner:
    """Classifies run folders under ``data_root`` into clean, interrupted or unreadable."""

    def __init__(
        self,
        data_root: Path,
        *,
        max_line_bytes: int = MAX_LINE_BYTES,
        max_read_bytes: int = MAX_JOURNAL_READ_BYTES,
        max_corrupt_records: int = MAX_CORRUPT_RECORDS,
    ) -> None:
        self.data_root = Path(data_root)
        self.max_line_bytes = max_line_bytes
        self.max_read_bytes = max_read_bytes
        self.max_corrupt_records = max_corrupt_records

    def scan(self) -> RecoveryReport:
        if not self.data_root.exists():
            return RecoveryReport(())
        root = self.data_root.resolve()
        if not root.is_dir():
            return RecoveryReport(())
        runs: list[RunSummary] = []
        folder_issues: list[Issue] = []
        try:
            entries = sorted(root.iterdir(), key=lambda p: p.name)
        except OSError:
            return RecoveryReport(
                (), (issue("journal.retention.unsafe_path", level=Level.WARNING, entry=str(root)),)
            )
        for entry in entries:
            if entry.name.startswith("."):
                continue
            summary, issues = _summary_from_folder(
                entry,
                root,
                max_line_bytes=self.max_line_bytes,
                max_read_bytes=self.max_read_bytes,
                max_corrupt_records=self.max_corrupt_records,
            )
            if summary is not None:
                runs.append(summary)
            folder_issues.extend(issues)
        runs.sort(key=lambda r: (r.started_wall_ns, r.run_id))
        return RecoveryReport(tuple(runs), tuple(folder_issues))

    def recoverable_runs(self) -> tuple[RunSummary, ...]:
        """Runs interrupted by crash/kill and offered for export on restart (ES 6.3)."""
        return tuple(r for r in self.scan().runs if r.status is RunStatusClass.INTERRUPTED)


@dataclass(frozen=True, slots=True)
class ExportBundle:
    folder: Path
    rows_csv: Path
    long_csv: Path
    run_json: Path
    experiment_json: Path
    journal_jsonl: Path
    row_count: int
    sample_count: int
    journal_record_count: int
    clean_finished: bool
    dropped_samples: int = 0
    issues: tuple[Issue, ...] = ()


def _atomic_write_csv_chunks(
    path: Path, chunks: Iterator[str], *, bom: bool, platform: str
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            if bom:
                handle.write(b"\xef\xbb\xbf")
            for chunk in chunks:
                handle.write(chunk.encode("utf-8", errors="replace"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    fsync_directory(path.parent, platform)


def _atomic_copy_prefix(src: Path, dst: Path, limit: int, *, platform: str) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=str(dst.parent))
    tmp = Path(tmp_name)
    try:
        with open(src, "rb") as in_handle, os.fdopen(fd, "wb") as out_handle:
            remaining = max(0, limit)
            while remaining > 0:
                data = in_handle.read(min(1_048_576, remaining))
                if not data:
                    break
                out_handle.write(data)
                remaining -= len(data)
            out_handle.flush()
            os.fsync(out_handle.fileno())
        os.replace(tmp, dst)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    fsync_directory(dst.parent, platform)


def _is_numeric_cell(cell: str) -> bool:
    if cell == "":
        return True
    if cell.startswith("'") or cell[0] in ("+", "@"):
        return False
    try:
        v = float(cell)
    except ValueError:
        return False
    return math.isfinite(v)


def _normalize_recording_row(row: list[str]) -> list[str]:
    out: list[str] = []
    for idx, cell in enumerate(row):
        if idx in (0, 2, 7, 8):
            out.append(cell if _is_numeric_cell(cell) else "")
        elif idx == 5:
            out.append(cell if cell.isdigit() else "")
        else:
            out.append(safe_csv_text(cell))
    return out


def _recording_rows_stream(path: Path) -> tuple[Iterator[list[str]], bool]:
    """Stream recording.csv rows with cell size cap; returns (rows, header_ok)."""
    if not path.is_file() or path.is_symlink():
        return iter(()), False
    with open(path, "rb") as probe:
        first = probe.readline(4096).decode("utf-8-sig", errors="replace").rstrip("\r\n")
    found_delim = ""
    for delim in (",", ";", "\t"):
        probe_row = next(csv.reader([first], delimiter=delim), None)
        if probe_row is not None and tuple(probe_row) == LONG_CSV_HEADER:
            found_delim = delim
            break
    if not found_delim:
        return iter(()), False

    def _gen() -> Iterator[list[str]]:
        old_limit = csv.field_size_limit(65536)
        f: TextIO | None = None
        try:
            f = open(path, "r", encoding="utf-8-sig", newline="", errors="replace")
            reader = csv.reader(f, delimiter=found_delim)
            next(reader, None)  # header already verified above
            for row in reader:
                if len(row) == len(LONG_CSV_HEADER):
                    yield _normalize_recording_row(row)
        except csv.Error:
            return
        finally:
            if f is not None:
                f.close()
            csv.field_size_limit(old_limit)

    return _gen(), True


def _row_export_chunks(
    rows: tuple[RowRecord, ...],
    series_ids: list[str],
    t0_mono_ns: int,
    delimiter: str,
    include_value_times: bool,
) -> Iterator[str]:
    header_cells = [rows_csv_header([], False)[0], rows_csv_header([], False)[1]]
    for sid in series_ids:
        header_cells.append(safe_csv_text(sid))
        if include_value_times:
            header_cells.append(f"t_{sid}_s")
    yield render_csv_row(header_cells, delimiter)
    for row in rows:
        cells = [str(row.row_id), format_csv_seconds(row.t_run_ns)]
        for sid in series_ids:
            cells.append(format_csv_number(row.values.get(sid)))
            if include_value_times:
                vt = row.value_times_ns.get(sid)
                cells.append(format_csv_seconds(vt - t0_mono_ns if vt is not None else None))
        yield render_csv_row(cells, delimiter)


def _sample_journal_long_rows(
    records: tuple[JournalRecord, ...], t0_mono_ns: int
) -> Iterator[list[str]]:
    for rec in records:
        if rec.type != "sample":
            continue
        d = rec.data
        t_mono = _strict_int(d.get("t_mono_ns"))
        t_tx = _strict_int(d.get("t_tx_ns"))
        t_rx = _strict_int(d.get("t_rx_ns"))
        row_id = _strict_int(d.get("row_id"))
        name = d.get("series") if isinstance(d.get("series"), str) else ""
        unit = d.get("unit") if isinstance(d.get("unit"), str) else ""
        role = d.get("role") if isinstance(d.get("role"), str) else ""
        step = d.get("step_id") if isinstance(d.get("step_id"), str) else ""
        yield [
            format_csv_seconds(t_mono - t0_mono_ns if t_mono is not None else rec.run_ns),
            safe_csv_text(str(name)),
            format_csv_number(d.get("value")),
            safe_csv_text(str(unit)),
            safe_csv_text(str(role)),
            str(row_id) if row_id is not None and row_id > 0 else "",
            safe_csv_text(str(step)),
            format_csv_seconds(t_tx - t0_mono_ns if t_tx is not None else None),
            format_csv_seconds(t_rx - t0_mono_ns if t_rx is not None else None),
        ]


def _long_csv_chunks(
    rows: Iterator[list[str]], delimiter: str, counter: list[int]
) -> Iterator[str]:
    yield render_csv_row(LONG_CSV_HEADER, delimiter)
    for row in rows:
        counter[0] += 1
        yield render_csv_row(row, delimiter)


def _ordered_series_ids(header: JournalHeader, rows: tuple[RowRecord, ...]) -> list[str]:
    out = [s.id for s in header.series]
    seen = set(out)
    extras: set[str] = set()
    for r in rows:
        for sid in r.values:
            if sid not in seen:
                extras.add(sid)
    out.extend(sorted(extras))
    return out


def export_run(
    run: RunSummary | Path | str,
    *,
    data_root: Path | None = None,
    dest_dir: Path | None = None,
    delimiter: str = ",",
    bom: bool = False,
    include_value_times: bool = True,
    platform: str = sys.platform,
) -> ExportBundle:
    """Write complete ES 6.4 export bundle for a clean or recovered interrupted run.

    Performs file I/O on the caller thread (call from a worker thread in a UI app).
    Never modifies the live journal or live ``run.json`` manifest.
    """
    validate_csv_delimiter(delimiter)
    if isinstance(run, RunSummary):
        run_dir = run.folder
    elif isinstance(run, Path):
        run_dir = run
    elif data_root is not None and is_valid_run_id(run):
        run_dir = resolve_run_dir(data_root, run)
    else:
        run_dir = Path(run)
    run_root = run_dir.resolve()
    if not run_root.is_dir():
        raise FileNotFoundError(str(run_root))
    dest = Path(dest_dir).resolve() if dest_dir is not None else run_root / EXPORT_DIRNAME
    if dest == run_root:
        raise ValueError("export destination must differ from live run folder")
    dest.mkdir(parents=True, exist_ok=True)

    journal_src = run_root / JOURNAL_FILENAME
    if journal_src.is_symlink():
        raise ValueError("journal.error.path_escape")
    res = read_journal(journal_src)
    header = res.header
    if header is None:
        raise ValueError("journal.recovery.bad_header")
    t0 = header.t0_mono_ns
    rows = res.rows()
    series_ids = _ordered_series_ids(header, rows)

    rows_csv_path = dest / "rows.csv"
    _atomic_write_csv_chunks(
        rows_csv_path,
        _row_export_chunks(rows, series_ids, t0, delimiter, include_value_times),
        bom=bom,
        platform=platform,
    )

    long_csv_path = dest / "long.csv"
    counter = [0]
    rec_rows, rec_ok = _recording_rows_stream(run_root / RECORDING_FILENAME)
    source_rows = rec_rows if rec_ok else _sample_journal_long_rows(res.records, t0)
    _atomic_write_csv_chunks(
        long_csv_path,
        _long_csv_chunks(source_rows, delimiter, counter),
        bom=bom,
        platform=platform,
    )
    sample_count = counter[0]

    fin = res.final_record
    manifest_dropped = 0
    if fin is not None:
        dropped_val = _strict_int(fin.data.get("dropped_samples"))
        if dropped_val is not None:
            manifest_dropped = dropped_val
    meta: dict[str, object] = {
        "format": JOURNAL_FORMAT,
        "version": JOURNAL_VERSION,
        "run_id": header.run_id,
        "header": header.to_data(),
        "alignment_method": header.alignment_method,
        "dropped_samples": manifest_dropped,
        "counts": {
            "rows": len(rows),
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
            "last_committed_wall_ns": res.records[-1].wall_ns
            if res.records
            else header.started_wall_ns,
            "last_committed_run_ns": res.records[-1].run_ns if res.records else 0,
            "torn_tail": res.torn_tail,
            "corrupt_lines": res.corrupt_lines,
        },
    }
    run_json_path = dest / MANIFEST_FILENAME
    atomic_write_bytes(
        run_json_path,
        (json.dumps(meta, sort_keys=True, ensure_ascii=True, indent=2) + "\n").encode("utf-8"),
        platform=platform,
    )
    experiment_json_path = dest / EXPERIMENT_FILENAME
    from protobench.domain.program.journal import canonical_json_bytes

    atomic_write_bytes(
        experiment_json_path,
        canonical_json_bytes(header.experiment_snapshot) + b"\n",
        platform=platform,
    )
    journal_out = dest / JOURNAL_FILENAME
    _atomic_copy_prefix(journal_src, journal_out, res.last_valid_offset, platform=platform)
    return ExportBundle(
        folder=dest,
        rows_csv=rows_csv_path,
        long_csv=long_csv_path,
        run_json=run_json_path,
        experiment_json=experiment_json_path,
        journal_jsonl=journal_out,
        row_count=len(rows),
        sample_count=sample_count,
        journal_record_count=len(res.records),
        clean_finished=res.is_clean_finished,
        dropped_samples=manifest_dropped,
        issues=res.issues,
    )
