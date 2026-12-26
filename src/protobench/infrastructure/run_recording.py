"""Streaming recording CSV, raw capture writer thread and A47/E19 retention (W29).

Spec citations and policy decisions:
- AD 7.3 lines 973-982 (A47): samples are appended to a CSV recording file in the run
  folder by the log writer thread (crash-safe), one folder per run next to the journal
  and raw capture. Recording CSV uses the ES 6.4 line 617 ``long`` layout
  (``t_s, series, value, unit, role, row, step, t_tx_s, t_rx_s``): one line per sample,
  append-friendly without alignment, and numeric cells are unprefixed (ES 6.4 line 622).
- Raw capture (ES 6.3 line 603 keeps session raw bytes in session capture files and
  journal refers by session id / tx_id; AD 7.3 folder includes raw capture): run folder
  also holds ``raw_capture.jsonl`` for raw frames explicitly handed to
  ``record_raw`` by a headless caller/driver; no raw bytes are embedded in the journal.
- Flush + fsync cadence: default 0.25 s (<= ES 6.3 1 s bound) and immediately on
  ``flush_now`` / ``close``; all file I/O happens on the writer thread. Sample queue is
  bounded by ``max_pending_samples`` (excess counted in ``samples_dropped``); raw queue
  is bounded by ``max_pending_raw_bytes`` (excess counted in ``raw_dropped``) so a
  byte flood never blocks the caller or grows memory without bound (ES A-3/A64).
- Retention (A47 with E19, AD 7.3 line 982): A47/E19 specify no numeric caps, so
  defaults are routine constants (100 complete runs, 30 days, 10 GiB total bytes).
  Only CLEAN complete run folders are eligible (active runs and interrupted/crashed
  runs awaiting operator export are never auto-deleted; symlink/junction entries and
  entries escaping ``data_root`` are refused). Deletion order is deterministic:
  oldest reference wall time then ``run_id``; age cap, then count cap, then byte cap.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import BinaryIO, cast
from pathlib import Path

from protobench.application.ports import Clock
from protobench.application.run_journal import (
    error_code_text,
    error_errno,
    fsync_directory,
)
from protobench.application.run_journal_recovery import RecoveryScanner, RunSummary
from protobench.domain.program.journal import (
    MANIFEST_FILENAME,
    DEFAULT_FLUSH_INTERVAL_S,
    DEFAULT_RETENTION_MAX_AGE_S,
    DEFAULT_RETENTION_MAX_BYTES,
    DEFAULT_RETENTION_MAX_RUNS,
    LONG_CSV_HEADER,
    MAX_FLUSH_INTERVAL_S,
    RAW_CAPTURE_FILENAME,
    JOURNAL_FORMAT,
    RECORDING_FILENAME,
    RunStatusClass,
    SeriesKey,
    format_csv_number,
    format_csv_seconds,
    render_csv_row,
    resolve_run_dir,
    safe_csv_text,
    to_series_float,
    validate_csv_delimiter,
)
from protobench.domain.validation import Issue, Level, issue

__all__ = [
    "RecordingStats",
    "RetentionPolicy",
    "RetentionReport",
    "RunRecording",
    "SampleContext",
    "enforce_retention",
]


@dataclass(frozen=True, slots=True)
class SampleContext:
    unit: str = ""
    role: str = ""
    row_id: int | None = None
    step_id: str = ""
    t_tx_ns: int | None = None
    t_rx_ns: int | None = None
    series_label: str = ""


@dataclass(frozen=True, slots=True)
class RecordingStats:
    samples_enqueued: int
    samples_written: int
    samples_dropped: int
    raw_enqueued: int
    raw_written: int
    raw_dropped: int
    durable_samples: int
    last_fsync_monotonic: float
    error: str | None


@dataclass(frozen=True, slots=True)
class _SampleItem:
    seq: int
    key: SeriesKey
    t_ns: int
    value: float
    ctx: SampleContext
    line: bytes = b""


@dataclass(frozen=True, slots=True)
class _RawItem:
    seq: int
    session_id: str
    data: bytes
    direction: str
    t_mono_ns: int


type _RecItem = _SampleItem | _RawItem


def _csv_sample_line(item: _SampleItem, t0_mono_ns: int, delimiter: str) -> str:
    c = item.ctx
    label = c.series_label if c.series_label else item.key[1]
    t0 = t0_mono_ns
    cells = [
        format_csv_seconds(item.t_ns - t0),
        safe_csv_text(label),
        format_csv_number(to_series_float(item.value)),
        safe_csv_text(c.unit),
        safe_csv_text(c.role),
        "" if c.row_id is None else str(c.row_id),
        safe_csv_text(c.step_id),
        format_csv_seconds(None if c.t_tx_ns is None else c.t_tx_ns - t0),
        format_csv_seconds(None if c.t_rx_ns is None else c.t_rx_ns - t0),
    ]
    return render_csv_row(cells, delimiter)


def _raw_line(item: _RawItem) -> bytes:
    obj = {
        "type": "frame",
        "session_id": item.session_id,
        "direction": item.direction,
        "t_mono_ns": item.t_mono_ns,
        "hex": item.data.hex(),
    }
    return (json.dumps(obj, ensure_ascii=True, sort_keys=True) + "\n").encode(
        "utf-8", errors="replace"
    )


def _resolve_t0_ns(folder: Path, clock: Clock, explicit: int | None) -> int:
    if explicit is not None:
        return explicit
    manifest = folder / MANIFEST_FILENAME
    try:
        if (
            manifest.is_file()
            and not manifest.is_symlink()
            and manifest.stat().st_size <= 4 * 1024 * 1024
        ):
            raw_data: object = json.loads(manifest.read_text("utf-8"))
            if isinstance(raw_data, dict):
                data = cast("dict[str, object]", raw_data)
                if data.get("format") == JOURNAL_FORMAT:
                    t0 = data.get("t0_mono_ns")
                    if isinstance(t0, int) and not isinstance(t0, bool) and abs(t0) <= (1 << 62):
                        return t0
    except (OSError, ValueError, TypeError):
        pass
    return clock.monotonic_ns()


class RunRecording:
    """Writer-thread streaming recording CSV and per-run raw capture log."""

    def __init__(
        self,
        run_dir: Path,
        *,
        clock: Clock,
        t0_mono_ns: int | None = None,
        delimiter: str = ",",
        bom: bool = False,
        flush_interval_s: float = DEFAULT_FLUSH_INTERVAL_S,
        max_pending_samples: int = 50_000,
        max_pending_raw_bytes: int = 16 * 1024 * 1024,
        platform: str = sys.platform,
    ) -> None:
        validate_csv_delimiter(delimiter)
        if not (0.0 < flush_interval_s <= MAX_FLUSH_INTERVAL_S):
            raise ValueError("flush_interval_s must be in (0, 1.0]")
        if max_pending_samples < 1 or max_pending_raw_bytes < 1024:
            raise ValueError("recording queue bounds out of range")
        folder = Path(run_dir)
        if not folder.is_dir() or folder.is_symlink():
            raise ValueError("journal.error.path_escape")
        self.run_dir = folder
        self.layout_csv = folder / RECORDING_FILENAME
        self.layout_raw = folder / RAW_CAPTURE_FILENAME
        self._clock = clock
        self._t0_mono_ns = _resolve_t0_ns(folder, clock, t0_mono_ns)
        self._delimiter = delimiter
        self._flush_interval = float(flush_interval_s)
        self._max_pending_samples = max_pending_samples
        self._max_pending_raw_bytes = max_pending_raw_bytes
        self._platform = platform
        self._time_mono = time.monotonic

        self._cond = threading.Condition()
        self._queue: deque[_RecItem] = deque()
        self._contexts: dict[SeriesKey, SampleContext] = {}
        self._next_seq = 1
        self._durable_seq = 0
        self._raw_queued_bytes = 0
        self._queued_samples = 0
        self._closing = False
        self._closed = False
        self._clean_exit = False
        self._force_flush = False
        self._error: str | None = None
        self._error_handler: Callable[[], None] | None = None
        self._samples_enqueued = 0
        self._samples_written = 0
        self._samples_dropped = 0
        self._raw_enqueued = 0
        self._raw_written = 0
        self._raw_dropped = 0
        self._durable_samples = 0
        self._last_fsync_mono = self._time_mono()

        bom_bytes = b"\xef\xbb\xbf" if bom else b""
        header_bytes = (render_csv_row(LONG_CSV_HEADER, delimiter)).encode("utf-8")
        csv_stream: BinaryIO | None = None
        raw_stream: BinaryIO | None = None
        try:
            csv_stream = open(self.layout_csv, "xb")
            csv_stream.write(bom_bytes + header_bytes)
            csv_stream.flush()
            os.fsync(csv_stream.fileno())
            raw_stream = open(self.layout_raw, "xb")
            raw_hdr = (
                json.dumps({"type": "raw_capture", "v": 1, "t0_mono_ns": self._t0_mono_ns}) + "\n"
            ).encode("utf-8")
            raw_stream.write(raw_hdr)
            raw_stream.flush()
            os.fsync(raw_stream.fileno())
            fsync_directory(folder, platform)
        except BaseException:
            for stream in (csv_stream, raw_stream):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            for path, created in (
                (self.layout_csv, csv_stream is not None),
                (self.layout_raw, raw_stream is not None),
            ):
                if created:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
            raise
        self._csv_stream = csv_stream
        self._raw_stream: BinaryIO = raw_stream
        self._thread = threading.Thread(
            target=self._run, name=f"recording-writer-{folder.name}", daemon=True
        )
        self._thread.start()

    def set_error_handler(self, cb: Callable[[], None] | None) -> None:
        """Notify the driver of a failed write without stepping the runner here."""
        with self._cond:
            self._error_handler = cb

    @property
    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def set_context(
        self,
        key: SeriesKey,
        *,
        unit: str = "",
        role: str = "",
        row_id: int | None = None,
        step_id: str = "",
        t_tx_ns: int | None = None,
        t_rx_ns: int | None = None,
        series_label: str = "",
    ) -> None:
        ctx = SampleContext(unit, role, row_id, step_id, t_tx_ns, t_rx_ns, series_label)
        with self._cond:
            if key in self._contexts or len(self._contexts) < 4096:
                self._contexts[key] = ctx

    def append(self, key: SeriesKey, t_ns: int, value: float) -> None:
        """``SeriesSink.append`` port: enqueue using current per-key context (AD 7.4)."""
        with self._cond:
            ctx = self._contexts.get(key, SampleContext())
        self._enqueue_sample(_SampleItem(0, key, t_ns, value, ctx))

    def record_sample(
        self,
        key: SeriesKey,
        t_ns: int,
        value: float,
        *,
        unit: str = "",
        role: str = "",
        row_id: int | None = None,
        step_id: str = "",
        t_tx_ns: int | None = None,
        t_rx_ns: int | None = None,
        series_label: str = "",
    ) -> bool:
        ctx = SampleContext(unit, role, row_id, step_id, t_tx_ns, t_rx_ns, series_label)
        return self._enqueue_sample(_SampleItem(0, key, t_ns, value, ctx))

    def _enqueue_sample(self, item: _SampleItem) -> bool:
        val = to_series_float(item.value)
        if val is None or isinstance(item.t_ns, bool) or abs(item.t_ns) > (1 << 62):
            with self._cond:
                self._samples_dropped += 1
            return False
        norm = _SampleItem(0, item.key, item.t_ns, val, item.ctx)
        try:
            line_bytes = _csv_sample_line(norm, self._t0_mono_ns, self._delimiter).encode(
                "utf-8", errors="replace"
            )
        except (TypeError, ValueError, OverflowError):
            with self._cond:
                self._samples_dropped += 1
            return False
        with self._cond:
            if self._closing or self._closed or self._error is not None:
                return False
            if self._queued_samples >= self._max_pending_samples:
                self._samples_dropped += 1
                self._cond.notify_all()
                return False
            seq = self._next_seq
            self._next_seq += 1
            self._queue.append(_SampleItem(seq, item.key, item.t_ns, val, item.ctx, line_bytes))
            self._samples_enqueued += 1
            self._queued_samples += 1
            self._cond.notify_all()
            return True

    def record_raw(
        self, session_id: str, data: bytes, *, direction: str = "rx", t_mono_ns: int | None = None
    ) -> bool:
        ts = self._clock.monotonic_ns() if t_mono_ns is None else t_mono_ns
        payload = bytes(data)
        with self._cond:
            if self._closing or self._closed or self._error is not None:
                return False
            cost = len(payload) + 64
            if self._raw_queued_bytes + cost > self._max_pending_raw_bytes:
                self._raw_dropped += 1
                self._cond.notify_all()
                return False
            seq = self._next_seq
            self._next_seq += 1
            self._queue.append(_RawItem(seq, session_id, payload, direction, ts))
            self._raw_queued_bytes += cost
            self._raw_enqueued += 1
            self._cond.notify_all()
            return True

    @property
    def stats(self) -> RecordingStats:
        with self._cond:
            return RecordingStats(
                samples_enqueued=self._samples_enqueued,
                samples_written=self._samples_written,
                samples_dropped=self._samples_dropped,
                raw_enqueued=self._raw_enqueued,
                raw_written=self._raw_written,
                raw_dropped=self._raw_dropped,
                durable_samples=self._durable_samples,
                last_fsync_monotonic=self._last_fsync_mono,
                error=self._error,
            )

    @property
    def thread_id(self) -> int | None:
        return self._thread.ident

    @property
    def t0_mono_ns(self) -> int:
        """Monotonic clock anchor used for CSV ``t_s`` (matches journal header when wired)."""
        return self._t0_mono_ns

    def _is_writer_thread(self) -> bool:
        return self._thread.ident is not None and threading.get_ident() == self._thread.ident

    def flush_now(self, timeout_s: float = 2.0) -> bool:
        if self._is_writer_thread():
            try:
                self._csv_stream.flush()
                self._raw_stream.flush()
            except Exception:
                return False
            return self._error is None
        with self._cond:
            if self._closed:
                return self._error is None and self._clean_exit
            target = self._next_seq - 1
            self._force_flush = True
            self._cond.notify_all()
            self._cond.wait_for(
                lambda: self._durable_seq >= target or self._closed or self._error is not None,
                timeout=max(0.0, timeout_s),
            )
            return self._durable_seq >= target and self._error is None

    def _drain_batch_locked(self) -> list[_RecItem]:
        batch = list(self._queue)
        self._queue.clear()
        self._raw_queued_bytes = 0
        self._queued_samples = 0
        return batch

    def _write_batch(
        self, batch: list[_RecItem], csv_stream: BinaryIO, raw_stream: BinaryIO
    ) -> tuple[int, int]:
        csv_out = bytearray()
        raw_out = bytearray()
        ns_written = 0
        nr_written = 0
        for item in batch:
            if isinstance(item, _SampleItem):
                line_b = item.line or _csv_sample_line(
                    item, self._t0_mono_ns, self._delimiter
                ).encode("utf-8", errors="replace")
                csv_out.extend(line_b)
                ns_written += 1
            else:
                raw_out.extend(_raw_line(item))
                nr_written += 1
        if csv_out:
            csv_stream.write(bytes(csv_out))
            csv_stream.flush()
        if raw_out:
            raw_stream.write(bytes(raw_out))
            raw_stream.flush()
        return ns_written, nr_written

    def _fsync_all(self, csv_stream: BinaryIO, raw_stream: BinaryIO) -> None:
        csv_stream.flush()
        raw_stream.flush()
        os.fsync(csv_stream.fileno())
        os.fsync(raw_stream.fileno())

    def _run(self) -> None:
        csv_stream, raw_stream = self._csv_stream, self._raw_stream
        last_fsync = self._time_mono()
        last_written_seq = 0
        dirty = False
        try:
            while True:
                with self._cond:
                    self._cond.wait_for(
                        lambda: bool(self._queue) or self._closing or self._force_flush,
                        timeout=self._flush_interval,
                    )
                    batch = self._drain_batch_locked()
                    force_now = self._force_flush
                    self._force_flush = False
                    closing_now = self._closing
                if batch:
                    ns_w, nr_w = self._write_batch(batch, csv_stream, raw_stream)
                    dirty = True
                    last_written_seq = batch[-1].seq
                    with self._cond:
                        self._samples_written += ns_w
                        self._raw_written += nr_w
                now = self._time_mono()
                queue_empty = not self._queue
                due = now - last_fsync >= self._flush_interval
                if dirty and (force_now or due or (closing_now and queue_empty)):
                    self._fsync_all(csv_stream, raw_stream)
                    with self._cond:
                        self._durable_samples = self._samples_written
                        self._durable_seq = max(self._durable_seq, last_written_seq)
                        self._last_fsync_mono = now
                        self._cond.notify_all()
                    dirty = False
                    last_fsync = self._time_mono()
                if closing_now and queue_empty and not dirty:
                    break
        except Exception as exc:
            with self._cond:
                if self._error is None:
                    self._error = error_code_text(exc)
                self._clean_exit = False
                on_error = self._error_handler
            if on_error is not None:
                on_error()
        else:
            with self._cond:
                self._clean_exit = True
        finally:
            for stream in (csv_stream, raw_stream):
                try:
                    stream.close()
                except OSError:
                    pass
            fsync_directory(self.run_dir, self._platform)
            with self._cond:
                self._closed = True
                self._cond.notify_all()

    def close(self, timeout_s: float = 5.0) -> bool:
        with self._cond:
            if not self._closed:
                self._closing = True
                self._force_flush = True
                self._cond.notify_all()
            t = self._thread
        if self._is_writer_thread():
            return self._error is None
        t.join(max(0.0, timeout_s))
        return not t.is_alive() and self._closed and self._error is None and self._clean_exit


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    max_runs: int = DEFAULT_RETENTION_MAX_RUNS
    max_age_s: float = DEFAULT_RETENTION_MAX_AGE_S
    max_total_bytes: int = DEFAULT_RETENTION_MAX_BYTES

    def __post_init__(self) -> None:
        if self.max_runs < 0 or self.max_age_s < 0.0 or self.max_total_bytes < 0:
            raise ValueError("retention limits must be non-negative")


@dataclass(frozen=True, slots=True)
class RetentionReport:
    removed: tuple[str, ...]
    removed_bytes: int
    kept_complete: int
    skipped_incomplete_or_active: int
    remaining_bytes: int
    issues: tuple[Issue, ...] = ()


def _folder_size(folder: Path) -> int:
    total = 0
    for root_dir, _dirs, files in os.walk(str(folder), followlinks=False):
        for name in files:
            p = os.path.join(root_dir, name)
            try:
                st = os.lstat(p)
                if stat.S_ISREG(st.st_mode):
                    total += st.st_size
            except OSError:
                continue
        # Bound directory descent through symlinked subdirectories: os.walk followlinks=False
        # does not follow dir symlinks, and retention never removes anything outside target.
    return total


_FUTURE_SKEW_NS = 300 * 1_000_000_000


def _retention_ref_wall(r: RunSummary, now: int) -> int:
    """Deterministic retention reference time: far-future started_wall_ns falls back to mtime."""
    mtime = _mtime_ns(r.folder)
    started = r.started_wall_ns
    if started > now + _FUTURE_SKEW_NS:
        return min(mtime, now) if mtime > 0 else 0
    return started if started > 0 else mtime


def _mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


class _RetentionExecutor:
    def __init__(
        self, root: Path, active: frozenset[str], platform: str, sizes: dict[str, int]
    ) -> None:
        self.root = root
        self.active = active
        self.platform = platform
        self.sizes = sizes
        self.removed: list[str] = []
        self.removed_bytes = 0
        self.issues: list[Issue] = []

    def remove(self, run_id: str) -> bool:
        if run_id in self.active or run_id in self.removed:
            return False
        size = self.sizes.get(run_id, 0)
        try:
            target = resolve_run_dir(self.root, run_id)
        except ValueError:
            self.issues.append(
                issue("journal.retention.unsafe_path", level=Level.WARNING, entry=run_id)
            )
            return False
        if (
            target.is_symlink()
            or target.is_junction()
            or not target.is_dir()
            or target.resolve().parent != self.root
            or target == self.root
        ):
            self.issues.append(
                issue("journal.retention.unsafe_path", level=Level.WARNING, entry=str(target))
            )
            return False
        try:
            shutil.rmtree(target)
        except OSError as exc:
            self.issues.append(issue("journal.error.writer_failed", errno=error_errno(exc)))
            return False
        self.removed.append(run_id)
        self.removed_bytes += size
        return True


def enforce_retention(
    data_root: Path,
    policy: RetentionPolicy | None = None,
    *,
    active_run_ids: Collection[str] = (),
    now_wall_ns: int | None = None,
    wall_clock_ns: Callable[[], int] = time.time_ns,
    platform: str = sys.platform,
) -> RetentionReport:
    """Deterministically enforce A47/E19 count, age and byte budgets on complete runs."""
    pol = policy if policy is not None else RetentionPolicy()
    now = wall_clock_ns() if now_wall_ns is None else now_wall_ns
    active = frozenset(active_run_ids)
    root = Path(data_root).resolve()
    if not root.is_dir():
        return RetentionReport((), 0, 0, 0, 0, ())
    scan = RecoveryScanner(root).scan()
    summaries = {r.run_id: r for r in scan.runs}
    sizes = {rid: _folder_size(r.folder) for rid, r in summaries.items()}
    ex = _RetentionExecutor(root, active, platform, sizes)
    ex.issues.extend(scan.issues[:128])

    def ref_wall(r: RunSummary) -> int:
        return _retention_ref_wall(r, now)

    eligible = [r for r in scan.runs if r.status is RunStatusClass.CLEAN and r.run_id not in active]
    eligible.sort(key=lambda r: (ref_wall(r), r.run_id))

    max_age_ns = pol.max_age_s * 1_000_000_000.0
    for r in eligible:
        if now - ref_wall(r) > max_age_ns:
            ex.remove(r.run_id)
    remaining_eligible = [r for r in eligible if r.run_id not in ex.removed]
    if len(remaining_eligible) > pol.max_runs:
        excess = len(remaining_eligible) - pol.max_runs
        for r in remaining_eligible[:excess]:
            ex.remove(r.run_id)
    remaining_eligible = [r for r in remaining_eligible if r.run_id not in ex.removed]

    total_left = sum(size for rid, size in sizes.items() if rid not in ex.removed)
    if total_left > pol.max_total_bytes:
        for r in remaining_eligible:
            if total_left <= pol.max_total_bytes:
                break
            if ex.remove(r.run_id):
                total_left -= sizes.get(r.run_id, 0)

    if ex.removed:
        fsync_directory(root, platform)
    remaining_all = [rid for rid in summaries if rid not in ex.removed]
    kept_complete = sum(1 for rid in remaining_all if summaries[rid].status is RunStatusClass.CLEAN)
    skipped_open = sum(
        1
        for rid in remaining_all
        if summaries[rid].status is not RunStatusClass.CLEAN or rid in active
    )
    return RetentionReport(
        removed=tuple(ex.removed),
        removed_bytes=ex.removed_bytes,
        kept_complete=kept_complete,
        skipped_incomplete_or_active=skipped_open,
        remaining_bytes=sum(sizes[rid] for rid in remaining_all),
        issues=tuple(ex.issues[:256]),
    )
