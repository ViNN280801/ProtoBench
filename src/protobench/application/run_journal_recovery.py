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
  ``last_valid_offset``) into a separate export folder using fresh temp files +
  atomic ``os.replace``. Destination containment refuses live run roots (own or
  another run's), run-root ancestors, run source-of-truth folders, sibling runs and
  symlinked export directories or output files; never writes through a symlink.
- ``RecoveryScanner.scan`` isolates every folder in exception handling so one hostile
  or concurrently removed folder becomes UNREADABLE (or skipped) and never hides
  healthy recoverable runs (ES 6.3 lines 601-602, T13).
"""

from __future__ import annotations

import csv
import json
import math
import os
import sys
import tempfile
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from itertools import chain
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
    "RunExportData",
    "iter_journal_sample_rows",
    "iter_recording_rows",
    "recording_delimiter",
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
    sequence_valid: bool = True

    @property
    def final_record(self) -> JournalRecord | None:
        if self.records and self.records[-1].type == "final":
            return self.records[-1]
        return None

    @property
    def is_clean_finished(self) -> bool:
        return self.header is not None and self.final_record is not None and self.sequence_valid

    def rows(self) -> tuple[RowRecord, ...]:
        out: list[RowRecord] = []
        for rec in self.records:
            if rec.type == "row":
                try:
                    row = RowRecord.from_data(rec.data)
                except Exception:
                    continue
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
        self.sequence_valid = True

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
            try:
                h = JournalHeader.from_data(rec.data) if rec.type == "header" else None
            except Exception:
                h = None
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
        expected = self.last_seq + 1
        if rec.seq <= self.last_seq:
            self.sequence_valid = False
            self.issues.add(
                "journal.recovery.seq_gap", line=line_no, expected=expected, actual=rec.seq
            )
            return False
        if rec.seq != expected and not self.skip_seq_once:
            self.sequence_valid = False
            self.issues.add(
                "journal.recovery.seq_gap", line=line_no, expected=expected, actual=rec.seq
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

    try:
        with open(p, "rb") as f:
            file_size = os.fstat(f.fileno()).st_size
            while bytes_read < max_read_bytes:
                remaining_budget = max_read_bytes - bytes_read
                chunk = f.readline(min(max_line_bytes + 1, remaining_budget))
                if not chunk:
                    break
                line_no += 1
                try:
                    bytes_read, offset, stop = _handle_chunk(
                        st, f, chunk, line_no, offset, offset, bytes_read, max_read_bytes
                    )
                except Exception:
                    stop = st.on_bad_line(len(chunk), line_no, offset, False)
                if stop:
                    break
            if bytes_read >= max_read_bytes and not st.stopped_early and not st.torn_tail:
                if not _peek_eof(f):
                    st.stopped_early = True
                    issues.add(
                        "journal.recovery.truncated_file", limit=max_read_bytes, offset=offset
                    )
    except OSError:
        if st.header is None:
            issues.add("journal.recovery.bad_header")
        else:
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
        sequence_valid=st.sequence_valid,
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


def started_from_manifest(manifest: Mapping[str, object] | None) -> int:
    if manifest is None:
        return 0
    m_wall = _strict_int(manifest.get("started_wall_ns"))
    return m_wall if m_wall is not None and m_wall > 0 else 0


def _is_export_manifest(manifest: Mapping[str, object] | None) -> bool:
    return (
        manifest is not None
        and "header" in manifest
        and "counts" in manifest
        and "state" not in manifest
    )


def _unreadable_summary(
    entry: Path,
    run_id: str,
    journal_path: Path,
    manifest: Mapping[str, object] | None,
    manifest_state: str | None,
    issues: list[Issue],
) -> RunSummary:
    started = started_from_manifest(manifest)
    return RunSummary(
        run_id=run_id,
        folder=entry,
        status=RunStatusClass.UNREADABLE,
        header=None,
        manifest=manifest,
        manifest_state=manifest_state,
        records_count=0,
        last_wall_ns=started,
        last_run_ns=0,
        started_wall_ns=started,
        outcome=None,
        torn_tail=False,
        corrupt_lines=0,
        journal_path=journal_path,
        issues=tuple(issues),
    )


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
    if _is_export_manifest(manifest):
        return None, ()
    m_state_raw = manifest.get("state") if manifest is not None else None
    manifest_state = m_state_raw if isinstance(m_state_raw, str) else None

    if journal_path.is_symlink() or (journal_path.exists() and not journal_path.is_file()):
        extra_issues.append(
            issue("journal.retention.unsafe_path", level=Level.WARNING, entry=str(journal_path))
        )
        return (
            _unreadable_summary(
                entry, run_id, journal_path, manifest, manifest_state, extra_issues
            ),
            (),
        )
    if not journal_path.exists():
        extra_issues.append(issue("journal.recovery.bad_header"))
        return (
            _unreadable_summary(
                entry, run_id, journal_path, manifest, manifest_state, extra_issues
            ),
            (),
        )

    try:
        res = read_journal(
            journal_path,
            max_line_bytes=max_line_bytes,
            max_corrupt_records=max_corrupt_records,
            max_read_bytes=max_read_bytes,
        )
    except Exception:
        extra_issues.append(issue("journal.recovery.bad_header", level=Level.WARNING))
        return (
            _unreadable_summary(
                entry, run_id, journal_path, manifest, manifest_state, extra_issues
            ),
            (),
        )
    return _summary_from_result(
        entry, run_id, journal_path, manifest, manifest_state, res, extra_issues
    ), ()


def _summary_from_result(
    entry: Path,
    run_id: str,
    journal_path: Path,
    manifest: Mapping[str, object] | None,
    manifest_state: str | None,
    res: JournalReadResult,
    extra_issues: list[Issue],
) -> RunSummary:
    header = res.header
    started = header.started_wall_ns if header is not None else started_from_manifest(manifest)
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
    if header is not None and header.run_id != run_id:
        all_issues.append(issue("journal.recovery.bad_header", level=Level.WARNING))
        header_for_status = None
    else:
        header_for_status = header
    status = classify_run_status(
        res.is_clean_finished, header_for_status is not None, manifest_state
    )
    return RunSummary(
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

    def scan(self, *, exclude_ids: Callable[[], frozenset[str]] | None = None) -> RecoveryReport:
        """Sample live IDs after listing candidates, before opening any run files."""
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
        excluded: frozenset[str] = exclude_ids() if exclude_ids is not None else frozenset()
        for entry in entries:
            if entry.name.startswith(".") or entry.name in excluded:
                continue
            try:
                summary, issues = _summary_from_folder(
                    entry,
                    root,
                    max_line_bytes=self.max_line_bytes,
                    max_read_bytes=self.max_read_bytes,
                    max_corrupt_records=self.max_corrupt_records,
                )
            except Exception:
                folder_issues.append(issue("journal.recovery.bad_header", level=Level.WARNING))
                continue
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
    samples_from_journal: int = 0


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
        if path.is_symlink():
            raise ValueError("journal.error.path_escape")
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
        if dst.is_symlink():
            raise ValueError("journal.error.path_escape")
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


_CSV_FIELD_LIMIT_LOCK = threading.Lock()


def _next_csv_row_locked(reader: Iterator[list[str]]) -> list[str] | None:
    with _CSV_FIELD_LIMIT_LOCK:
        old_limit = csv.field_size_limit(65536)
        try:
            return next(reader, None)
        finally:
            csv.field_size_limit(old_limit)


def _complete_recording_lines(stream: TextIO) -> Iterator[str]:
    """A writer record ends with a newline even when its last cell is empty."""
    for index, line in enumerate(stream):
        if index and not line.endswith(("\r", "\n")):
            raise csv.Error("Incomplete recording row")
        yield line


def recording_delimiter(path: Path) -> str | None:
    """Detect a supported recording header before reading any samples."""
    if not path.is_file() or path.is_symlink():
        return None
    with open(path, "rb") as probe:
        first = probe.readline(4096).decode("utf-8-sig", errors="replace").rstrip("\r\n")
    for delim in (",", ";", "\t"):
        probe_row = next(csv.reader([first], delimiter=delim), None)
        if probe_row is not None and tuple(probe_row) == LONG_CSV_HEADER:
            return delim
    return None


def iter_recording_rows(
    path: Path, delimiter: str, csv_issues: list[Issue] | None = None
) -> Iterator[list[str]]:
    """Yield complete recording rows up to the first read error."""
    row_no = 1
    with open(path, "r", encoding="utf-8-sig", newline="", errors="replace") as f:
        reader = csv.reader(_complete_recording_lines(f), delimiter=delimiter)
        next(reader, None)  # header already verified above
        while True:
            try:
                row = _next_csv_row_locked(reader)
            except csv.Error:
                row_no += 1
                if csv_issues is not None:
                    csv_issues.append(
                        issue(
                            "journal.recovery.corrupt_line",
                            level=Level.WARNING,
                            line=row_no,
                            offset=0,
                        )
                    )
                return
            if row is None:
                return
            row_no += 1
            if len(row) == len(LONG_CSV_HEADER):
                yield _normalize_recording_row(row)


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


def iter_journal_sample_rows(
    records: Iterable[JournalRecord], t0_mono_ns: int, *, csv_text: bool
) -> Iterator[list[str]]:
    text = safe_csv_text if csv_text else str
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
            text(str(name)),
            format_csv_number(d.get("value")),
            text(str(unit)),
            text(str(role)),
            str(row_id) if row_id is not None and row_id > 0 else "",
            text(str(step)),
            format_csv_seconds(t_tx - t0_mono_ns if t_tx is not None else None),
            format_csv_seconds(t_rx - t0_mono_ns if t_rx is not None else None),
        ]


def _sample_key(row: list[str]) -> tuple[str | float, ...]:
    """Compare the complete exported sample, including its units, role and timestamps."""
    return tuple(
        float(cell) if cell and index in (0, 2, 7, 8) else cell for index, cell in enumerate(row)
    )


@dataclass
class _SampleRecovery:
    restored: int = 0

    def reconcile(
        self, recording: Iterator[list[str]], journal: Iterator[list[str]]
    ) -> Iterator[list[str]]:
        """Match each sample once. Keep CSV-only samples and legitimate repetitions.

        Stream both sources while aligned. On a gap, index only the remainder of
        the bounded journal. The recording CSV can be arbitrarily large.
        """
        current = next(journal, None)
        for row in recording:
            if current is None:
                yield row
                yield from recording
                return
            # Older SeriesStore recordings carry only time, series and value.
            if row != current and (any(row[3:]) or row[:3] != current[:3]):
                yield from self._merge_gap(chain((row,), recording), [current, *journal])
                return
            yield current
            current = next(journal, None)
        if current is not None:
            for sample in chain((current,), journal):
                self.restored += 1
                yield sample

    def _merge_gap(
        self, recording: Iterator[list[str]], journal: list[list[str]]
    ) -> Iterator[list[str]]:
        positions: dict[tuple[str | float, ...], list[int]] = {}
        for index in reversed(range(len(journal))):
            key = _sample_key(journal[index])
            positions.setdefault(key, []).append(index)
            positions.setdefault(key[:3], []).append(index)
        cursor = 0
        matched = bytearray(len(journal))
        for row in recording:
            key = _sample_key(row)
            candidates = positions.get(key if any(row[3:]) else key[:3])
            while candidates and matched[candidates[-1]]:
                candidates.pop()
            if not candidates:
                yield row
                continue
            end = candidates.pop()
            matched[end] = 1
            while cursor <= end:
                yield journal[cursor]
                cursor += 1
        self.restored = len(journal) - sum(matched)
        for index in range(cursor, len(journal)):
            yield journal[index]


class RunExportData:
    """Single pass over both sample sources for a run and its export metadata.

    Exhaust iter_long_rows() before serializing the manifest. Its counters describe the
    actual rows consumed, even when the recording has a partially written tail.
    """

    def __init__(self, run_root: Path, res: JournalReadResult) -> None:
        if res.header is None:
            raise ValueError("journal.recovery.bad_header")
        self.header = res.header
        self.rows = res.rows()
        self._res = res
        fin = res.final_record
        manifest, self._manifest_bad = _read_capped_manifest(run_root / MANIFEST_FILENAME)
        state = manifest.get("state") if manifest else None
        self.clean_finished = (
            classify_run_status(
                res.is_clean_finished, True, state if isinstance(state, str) else None
            )
            is RunStatusClass.CLEAN
        )
        final_data: Mapping[str, object] = fin.data if fin is not None else {}
        extra = _map(final_data.get("extra")) or {}
        self._journal_dropped = max(0, _strict_int(final_data.get("dropped_samples")) or 0)
        self._csv_dropped = max(0, _strict_int(extra.get("csv_dropped_samples")) or 0)
        # Each writer reports its own losses. A sample can survive in the other copy.
        self.dropped_samples = self._journal_dropped + self._csv_dropped
        self._csv_issues: list[Issue] = []
        self._recovery = _SampleRecovery()
        self.sample_count = 0
        self._recording = run_root / RECORDING_FILENAME

    def iter_long_rows(self, *, csv_text: bool = True) -> Iterator[list[str]]:
        self._csv_issues.clear()
        self._recovery = _SampleRecovery()
        self.sample_count = 0
        delimiter = recording_delimiter(self._recording)
        # Recorded text already carries the CSV guard. Match like for like.
        rows = iter_journal_sample_rows(
            self._res.records, self.header.t0_mono_ns, csv_text=csv_text or delimiter is not None
        )
        if delimiter is not None:
            recording = iter_recording_rows(self._recording, delimiter, self._csv_issues)
            rows = self._recovery.reconcile(recording, rows)
        for row in rows:
            self.sample_count += 1
            yield row

    @property
    def samples_from_journal(self) -> int:
        return self._recovery.restored

    @property
    def issues(self) -> tuple[Issue, ...]:
        issues = list(self._res.issues) + self._csv_issues
        if self._manifest_bad:
            issues.append(issue("journal.recovery.manifest_invalid", level=Level.WARNING))
        return tuple(issues)

    def manifest_text(self) -> str:
        header = self.header
        res = self._res
        fin = res.final_record
        csv_dropped = self._csv_dropped
        diagnostics: dict[str, int] = {}
        if csv_dropped or self.samples_from_journal:
            diagnostics = {
                "samples_from_journal": self.samples_from_journal,
                "journal_dropped_samples": self._journal_dropped,
                "csv_dropped_samples": csv_dropped,
            }
        meta: dict[str, object] = {
            "format": JOURNAL_FORMAT,
            "version": JOURNAL_VERSION,
            "run_id": header.run_id,
            "header": header.to_data(),
            "alignment_method": header.alignment_method,
            "dropped_samples": self.dropped_samples,
            "counts": {
                "rows": len(self.rows),
                "samples": self.sample_count,
                "journal_records": len(res.records),
                "dropped_samples": self.dropped_samples,
            },
            "clean_finished": self.clean_finished,
            "outcome": fin.data.get("outcome") if fin is not None else None,
            "cleanup": fin.data.get("verdicts") if fin is not None else {},
            "unsafe_roles": fin.data.get("unsafe_roles") if fin is not None else [],
            "recovery": {
                "interrupted": not self.clean_finished,
                "last_committed_wall_ns": res.records[-1].wall_ns
                if res.records
                else header.started_wall_ns,
                "last_committed_run_ns": res.records[-1].run_ns if res.records else 0,
                "torn_tail": res.torn_tail,
                "corrupt_lines": res.corrupt_lines,
                "recording_truncated": bool(
                    self._csv_issues or self.samples_from_journal or csv_dropped
                ),
                **diagnostics,
            },
        }
        return json.dumps(meta, sort_keys=True, ensure_ascii=True, indent=2) + "\n"


def _long_csv_chunks(rows: Iterator[list[str]], delimiter: str) -> Iterator[str]:
    yield render_csv_row(LONG_CSV_HEADER, delimiter)
    for row in rows:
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


_EXPORT_NAMES = (
    "rows.csv",
    "long.csv",
    MANIFEST_FILENAME,
    EXPERIMENT_FILENAME,
    JOURNAL_FILENAME,
)


def _is_run_source_dir(path: Path) -> bool:
    try:
        if not path.is_dir() or path.is_symlink() or path.is_junction():
            return False
        manifest, _bad = _read_capped_manifest(path / MANIFEST_FILENAME)
        if _is_export_manifest(manifest):
            return False
        return (path / JOURNAL_FILENAME).exists() or (path / MANIFEST_FILENAME).exists()
    except OSError:
        return False


def _chain_has_symlink(path: Path, stop: Path) -> bool:
    cur = path
    while True:
        if cur == stop:
            return False
        if cur.is_symlink():
            return True
        if cur.parent == cur:
            return False
        cur = cur.parent


def _check_default_dest(run_root: Path) -> Path:
    raw = run_root / EXPORT_DIRNAME
    if raw.is_symlink() or raw.is_junction():
        raise ValueError("journal.error.path_escape")
    dest = raw.resolve()
    if dest == run_root or not dest.is_relative_to(run_root):
        raise ValueError("journal.error.path_escape")
    return dest


def _check_sibling_runs(dest: Path, run_root: Path, data_root: Path) -> None:
    if not data_root.is_dir():
        return
    for child in data_root.iterdir():
        try:
            c_res = child.resolve()
        except OSError:
            continue
        if c_res == run_root or not _is_run_source_dir(child):
            continue
        if dest == c_res or c_res in dest.parents:
            raise ValueError("journal.error.path_escape")


def _check_custom_dest(run_root: Path, data_root: Path, raw_dest: Path) -> Path:
    if raw_dest.is_symlink() or raw_dest.is_junction():
        raise ValueError("journal.error.path_escape")
    raw_abs = raw_dest.absolute()
    if raw_abs.is_relative_to(run_root):
        if _chain_has_symlink(raw_abs, run_root):
            raise ValueError("journal.error.path_escape")
    elif raw_abs.is_relative_to(data_root):
        if _chain_has_symlink(raw_abs, data_root):
            raise ValueError("journal.error.path_escape")
    dest = raw_dest.resolve()
    if dest == run_root or dest == data_root or dest in run_root.parents:
        raise ValueError("journal.error.path_escape")
    if _is_run_source_dir(dest):
        raise ValueError("journal.error.path_escape")
    for anc in dest.parents:
        if anc != run_root and _is_run_source_dir(anc):
            raise ValueError("journal.error.path_escape")
    _check_sibling_runs(dest, run_root, data_root)
    if dest.is_relative_to(data_root) and not dest.is_relative_to(run_root):
        if dest.parent == data_root:
            raise ValueError("journal.error.path_escape")
    return dest


def _validate_export_dest(
    run_root: Path, dest_dir: Path | None, data_root: Path | None, *, new_dest_only: bool = False
) -> Path:
    data_root_res = Path(data_root).resolve() if data_root is not None else run_root.parent
    if data_root is not None and not run_root.is_relative_to(data_root_res):
        raise ValueError("journal.error.path_escape")
    if dest_dir is None:
        dest = _check_default_dest(run_root)
    else:
        dest = _check_custom_dest(run_root, data_root_res, Path(dest_dir))
    dest.mkdir(parents=True, exist_ok=not new_dest_only)
    if dest.is_symlink() or dest.resolve() != dest:
        raise ValueError("journal.error.path_escape")
    for name in _EXPORT_NAMES:
        target = dest / name
        if target.is_symlink() or target.is_junction() or target.parent.resolve() != dest:
            raise ValueError("journal.error.path_escape")
    return dest


def _clean_export_tmp_files(dest: Path) -> None:
    for name in _EXPORT_NAMES:
        for stale in dest.glob(f".{name}.*.tmp"):
            try:
                if not stale.is_symlink() and stale.is_file():
                    stale.unlink(missing_ok=True)
            except OSError:
                continue


def export_run(
    run: RunSummary | Path | str,
    *,
    data_root: Path | None = None,
    dest_dir: Path | None = None,
    new_dest_only: bool = False,
    delimiter: str = ",",
    bom: bool = False,
    include_value_times: bool = True,
    platform: str = sys.platform,
) -> ExportBundle:
    """Write complete ES 6.4 export bundle for a clean or recovered interrupted run.

    Performs file I/O on the caller thread (call from a worker thread in a UI app).
    Never modifies the live journal or live ``run.json`` manifest, never follows a
    symlinked export folder or target file, and refuses another run's root or data root.
    With new_dest_only, creating the destination fails if it already exists.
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

    journal_src = run_root / JOURNAL_FILENAME
    if journal_src.is_symlink() or not journal_src.is_file():
        raise ValueError("journal.error.path_escape")
    res = read_journal(journal_src)
    data = RunExportData(run_root, res)
    header = data.header
    dest = _validate_export_dest(run_root, dest_dir, data_root, new_dest_only=new_dest_only)
    t0 = header.t0_mono_ns
    rows = data.rows
    series_ids = _ordered_series_ids(header, rows)

    rows_csv_path = dest / "rows.csv"
    _atomic_write_csv_chunks(
        rows_csv_path,
        _row_export_chunks(rows, series_ids, t0, delimiter, include_value_times),
        bom=bom,
        platform=platform,
    )

    long_csv_path = dest / "long.csv"
    _atomic_write_csv_chunks(
        long_csv_path,
        _long_csv_chunks(data.iter_long_rows(), delimiter),
        bom=bom,
        platform=platform,
    )
    run_json_path = dest / MANIFEST_FILENAME
    atomic_write_bytes(run_json_path, data.manifest_text().encode("utf-8"), platform=platform)
    experiment_json_path = dest / EXPERIMENT_FILENAME
    from protobench.domain.program.journal import canonical_json_bytes

    atomic_write_bytes(
        experiment_json_path,
        canonical_json_bytes(header.experiment_snapshot) + b"\n",
        platform=platform,
    )
    journal_out = dest / JOURNAL_FILENAME
    _atomic_copy_prefix(journal_src, journal_out, res.last_valid_offset, platform=platform)
    _clean_export_tmp_files(dest)
    return ExportBundle(
        folder=dest,
        rows_csv=rows_csv_path,
        long_csv=long_csv_path,
        run_json=run_json_path,
        experiment_json=experiment_json_path,
        journal_jsonl=journal_out,
        row_count=len(rows),
        sample_count=data.sample_count,
        journal_record_count=len(res.records),
        clean_finished=data.clean_finished,
        dropped_samples=data.dropped_samples,
        issues=data.issues,
        samples_from_journal=data.samples_from_journal,
    )
