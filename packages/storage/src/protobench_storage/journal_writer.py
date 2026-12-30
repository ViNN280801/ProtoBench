"""Append-only measurement journal with bounded queues and durable run boundaries.

Creating a run exclusively reserves a new directory and syncs the header and
running manifest. Callers encode and enqueue records under a lock. Refused
records consume no sequence number. The background writer flushes each batch
and syncs periodically or on a state change, fault or failed transaction.

Call finish() to sync the final record and publish the finished manifest.
Recovery accepts a complete journal when the manifest is absent. A running
manifest still marks the run as interrupted. Calling close() alone flushes
the queue but leaves the run available for recovery.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from secrets import token_hex
from typing import BinaryIO, Protocol, Self, cast

from protobench_storage.atomic import atomic_write_bytes as atomic_write_bytes
from protobench_storage.atomic import fsync_directory
from protobench_storage.journal import (
    DEFAULT_FLUSH_INTERVAL_S,
    IMMEDIATE_FLUSH_TYPES,
    JOURNAL_FORMAT,
    JOURNAL_VERSION,
    MAX_DATA_FIELDS,
    MAX_FLUSH_INTERVAL_S,
    MAX_LINE_BYTES,
    JournalHeader,
    JournalLineError,
    JournalRecord,
    KnownType,
    RowRecord,
    RunFolderLayout,
    SeriesKey,
    encode_record,
    folder_layout,
    is_valid_run_id,
    make_row_record,
    resolve_run_dir,
    to_series_float,
    validate_run_id,
)

_SAFE_ROLE_VERDICTS = frozenset({"done", "not needed", "safe"})


class Clock(Protocol):
    """Time source shared with the instrument or runner that timestamps each sample."""

    def monotonic_ns(self) -> int: ...


def new_run_id(wall_ns: int | None = None) -> str:
    """Collision-resistant run id safe on Windows/Linux/macOS (never path chars)."""
    ns = time.time_ns() if wall_ns is None else wall_ns
    stamp = datetime.fromtimestamp(ns / 1_000_000_000.0, UTC).strftime("%Y%m%dT%H%M%S%fZ")
    candidate = f"run-{stamp}-{token_hex(4)}"
    return candidate if is_valid_run_id(candidate) else f"run-{token_hex(12)}"


def _tx_value(value: object) -> object:
    if isinstance(value, (int, float, bool)):
        return to_series_float(value)
    # Match the journal codec before strict JSON validation of the event.
    return value.hex() if isinstance(value, bytes) else value


def enum_text(value: object) -> str:
    if isinstance(value, Enum):
        return str(value.value)
    return str(value)


@dataclass(frozen=True, slots=True)
class JournalStats:
    enqueued: int
    durable_records: int
    dropped_samples: int
    dropped_events: int
    oversize_dropped: int
    rate_limited_faults: int
    last_durable_seq: int
    last_durable_wall_ns: int
    last_durable_run_ns: int
    last_fsync_monotonic: float
    error: str | None


@dataclass(frozen=True, slots=True)
class _Item:
    seq: int
    type: str
    run_ns: int
    wall_ns: int
    data: Mapping[str, object]
    droppable: bool
    line: bytes = b""

    def as_record(self) -> JournalRecord:
        return JournalRecord(self.seq, self.type, self.run_ns, self.wall_ns, self.data)


def error_code_text(exc: BaseException) -> str:
    """Stable machine/log error label without raw OS-locale English text."""
    if isinstance(exc, OSError) and exc.errno is not None:
        return f"errno:{exc.errno}"
    return "journal.error.writer_failed"


def error_errno(exc: BaseException) -> int:
    """Integer errno for ``journal.error.writer_failed`` (0 when unavailable)."""
    return exc.errno if isinstance(exc, OSError) and exc.errno is not None else 0


class RunJournalWriter:
    """Append-only JSONL run journal with background thread and fsync boundaries."""

    def __init__(
        self,
        data_root: Path,
        *,
        header: JournalHeader,
        clock: Clock,
        flush_interval_s: float = DEFAULT_FLUSH_INTERVAL_S,
        max_pending_records: int = 100_000,
        max_pending_sample_records: int = 50_000,
        max_queue_bytes: int = 64 * 1024 * 1024,
        max_line_bytes: int = MAX_LINE_BYTES,
        wall_clock_ns: Callable[[], int] = time.time_ns,
        platform: str = sys.platform,
        fault_limit_per_window: int = 64,
        fault_window_s: float = 10.0,
        time_mono: Callable[[], float] = time.monotonic,
    ) -> None:
        if not (0.0 < flush_interval_s <= MAX_FLUSH_INTERVAL_S):
            raise ValueError("flush_interval_s must be in (0, 1.0]")
        if max_pending_records < 16 or max_pending_sample_records < 1 or max_line_bytes < 1024:
            raise ValueError("journal limits out of range")
        validate_run_id(header.run_id)
        header_data = header.to_data()
        if JournalHeader.from_data(header_data) is None:
            raise ValueError("journal.recovery.bad_header")
        root = Path(data_root).resolve()
        root.mkdir(parents=True, exist_ok=True)
        run_dir = resolve_run_dir(root, header.run_id)
        os.mkdir(run_dir, 0o700)  # exclusive creation; FileExistsError if path ever reused
        self.run_dir = run_dir
        self.run_id = header.run_id
        self.layout: RunFolderLayout = folder_layout(run_dir)
        self.header = header
        self._clock = clock
        self._wall_clock_ns = wall_clock_ns
        self._platform = platform
        self._flush_interval = float(flush_interval_s)
        self._max_pending_records = max_pending_records
        self._hard_pending_cap = max_pending_records * 8
        self._max_pending_samples = max_pending_sample_records
        self._max_queue_bytes = max_queue_bytes
        self._max_line_bytes = max_line_bytes
        self._fault_limit = max(1, fault_limit_per_window)
        self._fault_window_s = fault_window_s
        self._time_mono = time_mono

        self._cond = threading.Condition()
        self._queue: deque[_Item] = deque()
        self._queue_bytes = 0
        self._queued_samples = 0
        self._next_seq = 1
        self._next_row_id = 1
        self._closing = False
        self._finished = False
        self._closed = False
        self._clean_exit = False
        self._force_flush = False
        self._error: str | None = None
        self._error_handler: Callable[[], None] | None = None
        self._finalize: tuple[str, dict[str, str], str, dict[str, object]] | None = None
        self._durable_seq = 0
        self._durable_wall_ns = header.started_wall_ns
        self._durable_run_ns = 0
        self._durable_count = 1  # header record is fsynced before thread start
        self._enqueued = 0
        self._dropped_samples = 0
        self._dropped_events = 0
        self._oversize_dropped = 0
        self._rate_limited_faults = 0
        self._last_fsync_mono = self._time_mono()
        self._fault_window_start = self._time_mono()
        self._fault_counts: dict[tuple[str, str], int] = {}

        stream: BinaryIO | None = None
        try:
            stream = open(self.layout.journal, "xb")
            line = encode_record(
                JournalRecord(0, KnownType.HEADER.value, 0, header.started_wall_ns, header_data),
                max_line_bytes,
            )
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())
            atomic_write_bytes(
                self.layout.manifest, self._running_manifest_bytes(), platform=platform
            )
            fsync_directory(run_dir, platform)
            fsync_directory(root, platform)
        except BaseException:
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
            for partial in (self.layout.journal, self.layout.manifest):
                try:
                    partial.unlink(missing_ok=True)
                except OSError:
                    pass
            try:
                run_dir.rmdir()
            except OSError:
                pass
            raise
        self._stream: BinaryIO = stream
        self._thread = threading.Thread(
            target=self._run, name=f"journal-writer-{header.run_id}", daemon=True
        )
        self._thread.start()

    @classmethod
    def create(
        cls,
        data_root: Path,
        *,
        header: JournalHeader,
        clock: Clock,
        flush_interval_s: float = DEFAULT_FLUSH_INTERVAL_S,
        max_pending_records: int = 100_000,
        max_pending_sample_records: int = 50_000,
        max_queue_bytes: int = 64 * 1024 * 1024,
        max_line_bytes: int = MAX_LINE_BYTES,
        wall_clock_ns: Callable[[], int] = time.time_ns,
        platform: str = sys.platform,
        fault_limit_per_window: int = 64,
        fault_window_s: float = 10.0,
        time_mono: Callable[[], float] = time.monotonic,
    ) -> Self:
        return cls(
            data_root,
            header=header,
            clock=clock,
            flush_interval_s=flush_interval_s,
            max_pending_records=max_pending_records,
            max_pending_sample_records=max_pending_sample_records,
            max_queue_bytes=max_queue_bytes,
            max_line_bytes=max_line_bytes,
            wall_clock_ns=wall_clock_ns,
            platform=platform,
            fault_limit_per_window=fault_limit_per_window,
            fault_window_s=fault_window_s,
            time_mono=time_mono,
        )

    def set_error_handler(self, cb: Callable[[], None] | None) -> None:
        """Register callback invoked (on writer thread) when journal I/O fails."""
        with self._cond:
            self._error_handler = cb

    def _running_manifest_bytes(self) -> bytes:
        payload = {
            "format": JOURNAL_FORMAT,
            "version": JOURNAL_VERSION,
            "run_id": self.header.run_id,
            "state": "running",
            "t0_mono_ns": self.header.t0_mono_ns,
            "started_wall_ns": self.header.started_wall_ns,
            "dropped_samples": self._dropped_samples,
        }
        return (json.dumps(payload, sort_keys=True, ensure_ascii=True) + "\n").encode("utf-8")

    def _finished_manifest_bytes(
        self,
        outcome: str,
        verdicts: Mapping[str, str],
        error_code: str,
        extra: Mapping[str, object],
    ) -> bytes:
        unsafe = sorted(k for k, v in verdicts.items() if v not in _SAFE_ROLE_VERDICTS)
        payload = {
            "format": JOURNAL_FORMAT,
            "version": JOURNAL_VERSION,
            "run_id": self.header.run_id,
            "state": "finished",
            "outcome": outcome,
            "t0_mono_ns": self.header.t0_mono_ns,
            "started_wall_ns": self.header.started_wall_ns,
            "finished_wall_ns": self._wall_clock_ns(),
            "dropped_samples": self._dropped_samples,
            "dropped_events": self._dropped_events,
            "oversize_dropped": self._oversize_dropped,
            "rate_limited_faults": self._rate_limited_faults,
            "durable_records": self._durable_count,
            "verdicts": dict(verdicts),
            "unsafe_roles": unsafe,
            "cleanup": {"verdicts": dict(verdicts), "unsafe_roles": unsafe},
            "error_code": error_code,
            "extra": dict(extra),
        }
        return (
            json.dumps(payload, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n"
        ).encode("utf-8")

    def _rate_limited_locked(self, data: Mapping[str, object]) -> bool:
        now = self._time_mono()
        if now - self._fault_window_start > self._fault_window_s:
            self._fault_window_start = now
            self._fault_counts.clear()
        key = (str(data.get("code", "")), str(data.get("step_id", "")))
        count = self._fault_counts.get(key, 0)
        if count >= self._fault_limit:
            self._rate_limited_faults += 1
            return True
        self._fault_counts[key] = count + 1
        return False

    def _note_drop_locked(self, is_sample: bool, *, oversize: bool = False) -> int:
        if oversize:
            self._oversize_dropped += 1
        if is_sample:
            self._dropped_samples += 1
        else:
            self._dropped_events += 1
        return -1

    def _prepare_item(
        self,
        rtype: str,
        data: object,
        run_ns: int | None,
        t_mono_ns: int | None,
        droppable: bool,
    ) -> _Item:
        # Recovery accepts exactly one header, created before the writer thread starts.
        if rtype == KnownType.HEADER.value or not isinstance(data, Mapping):
            raise JournalLineError("shape")
        fields = cast("Mapping[str, object]", data)
        if len(fields) > MAX_DATA_FIELDS:
            raise JournalLineError("shape")
        mono = self._clock.monotonic_ns() if t_mono_ns is None else t_mono_ns
        if isinstance(mono, bool):
            raise JournalLineError("shape")
        elapsed = mono - self.header.t0_mono_ns if run_ns is None else run_ns
        wall = self._wall_clock_ns()
        values = dict(fields)
        json.dumps(values, allow_nan=False)
        record = JournalRecord(self._next_seq, rtype, elapsed, wall, values)
        line = encode_record(record, self._max_line_bytes)
        return _Item(record.seq, rtype, elapsed, wall, values, droppable, line)

    def _enqueue_locked(
        self,
        rtype: str,
        data: Mapping[str, object],
        run_ns: int | None,
        t_mono_ns: int | None,
        *,
        droppable: bool,
        force: bool,
        bypass_closing: bool = False,
    ) -> int:
        if (
            self._error is not None
            or self._closed
            or (not bypass_closing and (self._closing or self._finished))
        ):
            return -1
        is_sample = rtype == KnownType.SAMPLE.value
        try:
            item = self._prepare_item(rtype, data, run_ns, t_mono_ns, droppable)
        except JournalLineError:
            return self._note_drop_locked(is_sample)
        except (TypeError, ValueError, OverflowError, RecursionError):
            return self._note_drop_locked(is_sample, oversize=True)
        if rtype == KnownType.FAULT.value and self._rate_limited_locked(item.data):
            return -1
        cost = len(item.line)
        over_bounds = (
            len(self._queue) >= self._max_pending_records
            or self._queue_bytes + cost > self._max_queue_bytes
            or (is_sample and droppable and self._queued_samples >= self._max_pending_samples)
        )
        if over_bounds and (droppable or len(self._queue) >= self._hard_pending_cap):
            return self._note_drop_locked(is_sample)
        self._next_seq += 1
        self._queue.append(item)
        self._queue_bytes += cost
        if is_sample and droppable:
            self._queued_samples += 1
        self._enqueued += 1
        if force or rtype in IMMEDIATE_FLUSH_TYPES:
            self._force_flush = True
        self._cond.notify_all()
        return item.seq

    def record_event(
        self,
        kind: str,
        data: Mapping[str, object] | None = None,
        *,
        t_mono_ns: int | None = None,
        run_ns: int | None = None,
        flush: bool = False,
        critical: bool = True,
    ) -> int:
        """Return the sequence or -1 for a refused event without consuming a sequence.

        Use a lowercase ASCII letter followed by at most 31 lowercase letters,
        digits or underscores. The header is reserved for run creation.
        """
        with self._cond:
            return self._enqueue_locked(
                kind,
                {} if data is None else data,
                run_ns,
                t_mono_ns,
                droppable=not critical,
                force=flush,
            )

    def mark_state(self, state: str, *, t_mono_ns: int | None = None) -> int:
        with self._cond:
            return self._enqueue_locked(
                KnownType.STATE.value,
                {"state": state},
                None,
                t_mono_ns,
                droppable=False,
                force=True,
            )

    def next_row_id(self) -> int:
        with self._cond:
            row_id = self._next_row_id
            self._next_row_id += 1
            return row_id

    def record_row(
        self,
        row: RowRecord | None = None,
        *,
        values: Mapping[str, object] | None = None,
        value_times_ns: Mapping[str, int | None] | None = None,
        t_mono_ns: int | None = None,
        step_id: str = "",
        row_id: int | None = None,
    ) -> int:
        mono = self._clock.monotonic_ns() if t_mono_ns is None else t_mono_ns
        if row is None:
            rid = self.next_row_id() if row_id is None else row_id
            row = make_row_record(
                rid, mono, step_id, values or {}, value_times_ns or {}, self.header.t0_mono_ns
            )
        with self._cond:
            return self._enqueue_locked(
                KnownType.ROW.value, row.to_data(), None, mono, droppable=False, force=False
            )

    def record_tx(
        self,
        *,
        session_id: str,
        tx_id: int | str,
        status: str,
        t_tx_ns: int | None = None,
        t_rx_ns: int | None = None,
        role: str = "",
        step_id: str = "",
        values: Mapping[str, object] | None = None,
        error: str = "",
        command_id: str = "",
        planned_at_ns: int | None = None,
    ) -> int:
        clean_values = {k: _tx_value(v) for k, v in (values or {}).items()}
        data: dict[str, object] = {
            "session_id": session_id,
            "tx_id": tx_id,
            "status": status,
            "t_tx_ns": t_tx_ns,
            "t_rx_ns": t_rx_ns,
            "role": role,
            "step_id": step_id,
            "values": clean_values,
            "error": error,
            "command_id": command_id,
            "planned_at_ns": planned_at_ns,
        }
        mono = t_rx_ns if t_rx_ns is not None else self._clock.monotonic_ns()
        with self._cond:
            return self._enqueue_locked(
                KnownType.TX.value,
                data,
                None,
                mono,
                droppable=False,
                force=status != "answered",
            )

    def record_sample(
        self,
        key: SeriesKey,
        t_ns: int,
        value: float,
        *,
        unit: str = "",
        role: str = "",
        session_id: str = "",
        tx_id: int | None = None,
        t_tx_ns: int | None = None,
        t_rx_ns: int | None = None,
        row_id: int | None = None,
        step_id: str = "",
        critical: bool = False,
    ) -> int:
        val = to_series_float(value)
        if val is None or isinstance(t_ns, bool) or abs(t_ns) > (1 << 62):
            with self._cond:
                self._dropped_samples += 1
            return -1
        data = {
            "source": key[0],
            "series": key[1],
            "t_mono_ns": t_ns,
            "value": val,
            "unit": unit,
            "role": role,
            "session_id": session_id,
            "tx_id": tx_id,
            "t_tx_ns": t_tx_ns,
            "t_rx_ns": t_rx_ns,
            "row_id": row_id,
            "step_id": step_id,
        }
        with self._cond:
            return self._enqueue_locked(
                KnownType.SAMPLE.value,
                data,
                t_ns - self.header.t0_mono_ns,
                t_ns,
                droppable=not critical,
                force=False,
            )

    @property
    def stats(self) -> JournalStats:
        with self._cond:
            return JournalStats(
                enqueued=self._enqueued,
                durable_records=self._durable_count,
                dropped_samples=self._dropped_samples,
                dropped_events=self._dropped_events,
                oversize_dropped=self._oversize_dropped,
                rate_limited_faults=self._rate_limited_faults,
                last_durable_seq=self._durable_seq,
                last_durable_wall_ns=self._durable_wall_ns,
                last_durable_run_ns=self._durable_run_ns,
                last_fsync_monotonic=self._last_fsync_mono,
                error=self._error,
            )

    @property
    def thread_id(self) -> int | None:
        return self._thread.ident

    @property
    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def _is_writer_thread(self) -> bool:
        return self._thread.ident is not None and threading.get_ident() == self._thread.ident

    def wait_for_durable(self, seq: int, timeout_s: float = 2.0) -> bool:
        """Wait (without caller file I/O) until writer fsynced up to ``seq`` without error."""
        if seq < 1:
            return False
        if self._is_writer_thread():
            with self._cond:
                return self._durable_seq >= seq and self._error is None
        with self._cond:
            self._cond.wait_for(
                lambda: self._durable_seq >= seq or self._closed or self._error is not None,
                timeout=max(0.0, timeout_s),
            )
            return self._durable_seq >= seq and self._error is None

    def flush_now(self, timeout_s: float = 2.0) -> bool:
        if self._is_writer_thread():
            try:
                self._stream.flush()
                os.fsync(self._stream.fileno())
            except OSError:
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

    def _write_batch(self, batch: list[_Item], stream: BinaryIO) -> tuple[int, _Item | None]:
        buf = bytearray()
        last_item: _Item | None = None
        for item in batch:
            line = item.line or encode_record(item.as_record(), self._max_line_bytes)
            buf.extend(line)
            last_item = item
        if last_item is not None:
            stream.write(bytes(buf))
            stream.flush()  # push Python buffer to OS page cache every batch
        return len(batch), last_item

    def _fsync_batch(self, stream: BinaryIO, last_item: _Item, count_added: int) -> None:
        stream.flush()
        os.fsync(stream.fileno())
        now = self._time_mono()
        with self._cond:
            if last_item.seq > self._durable_seq:
                self._durable_seq = last_item.seq
                self._durable_wall_ns = last_item.wall_ns
                self._durable_run_ns = last_item.run_ns
            self._durable_count += count_added
            self._last_fsync_mono = now
            self._cond.notify_all()

    def _pop_batch_locked(self) -> list[_Item]:
        batch = list(self._queue)
        self._queue.clear()
        self._queue_bytes = 0
        for item in batch:
            if item.type == KnownType.SAMPLE.value and item.droppable:
                self._queued_samples -= 1
        return batch

    def _notify_error_handler(self) -> None:
        with self._cond:
            handler = self._error_handler
        if handler is not None:
            try:
                handler()
            except Exception:
                pass

    def _run(self) -> None:
        stream = self._stream
        last_fsync = self._time_mono()
        unsynced_last: _Item | None = None
        unsynced_count = 0
        try:
            while True:
                with self._cond:
                    self._cond.wait_for(
                        lambda: bool(self._queue) or self._closing or self._force_flush,
                        timeout=self._flush_interval,
                    )
                    batch = self._pop_batch_locked()
                    force_now = self._force_flush
                    self._force_flush = False
                    closing_now = self._closing
                if batch:
                    _n, unsynced_last = self._write_batch(batch, stream)
                    unsynced_count += _n
                due = self._time_mono() - last_fsync >= self._flush_interval
                if unsynced_last is not None and (force_now or due or closing_now):
                    self._fsync_batch(stream, unsynced_last, unsynced_count)
                    unsynced_last = None
                    unsynced_count = 0
                    last_fsync = self._time_mono()
                if closing_now and not self._queue and unsynced_last is None:
                    break
            with self._cond:
                fin = self._finalize
            if fin is not None:
                atomic_write_bytes(
                    self.layout.manifest,
                    self._finished_manifest_bytes(*fin),
                    platform=self._platform,
                )
            with self._cond:
                self._clean_exit = True
        except Exception as exc:
            with self._cond:
                if self._error is None:
                    self._error = error_code_text(exc)
                self._clean_exit = False
            self._notify_error_handler()
        finally:
            try:
                stream.close()
            except OSError:
                pass
            fsync_directory(self.run_dir, self._platform)
            with self._cond:
                self._closed = True
                self._cond.notify_all()

    def finish(
        self,
        outcome: str,
        *,
        verdicts: Mapping[str, object] | None = None,
        error_code: str = "",
        extra: Mapping[str, object] | None = None,
        at_ns: int | None = None,
        timeout_s: float = 5.0,
    ) -> bool:
        """Enqueue final record and complete cleanly; bounded wait on writer thread.

        Non-JSON-serializable, non-finite or oversize ``extra`` raises ``TypeError`` or
        ``ValueError`` synchronously on the caller BEFORE any state change or enqueue.
        """
        vmap = {k: enum_text(v) for k, v in (verdicts or {}).items()}
        extra_map = dict(extra or {})
        data: dict[str, object] = {
            "outcome": str(outcome),
            "verdicts": dict(vmap),
            "unsafe_roles": sorted(k for k, v in vmap.items() if v not in _SAFE_ROLE_VERDICTS),
            "error_code": str(error_code),
            "dropped_samples": self._dropped_samples,
            "rate_limited_faults": self._rate_limited_faults,
            "extra": extra_map,
        }
        json.dumps(data, sort_keys=True, ensure_ascii=True, allow_nan=False)
        encode_record(
            JournalRecord(self._next_seq, KnownType.FINAL.value, 0, self._wall_clock_ns(), data),
            self._max_line_bytes,
        )
        with self._cond:
            if self._finished:
                done = self._thread
            else:
                if self._closing or self._closed or self._error is not None:
                    return False
                seq = self._enqueue_locked(
                    KnownType.FINAL.value,
                    data,
                    None,
                    at_ns,
                    droppable=False,
                    force=True,
                    bypass_closing=True,
                )
                if seq < 0:
                    return False
                self._finalize = (str(outcome), vmap, str(error_code), extra_map)
                self._finished = True
                self._closing = True
                self._force_flush = True
                self._cond.notify_all()
                done = self._thread
        if threading.get_ident() == done.ident:
            return False
        done.join(max(0.0, timeout_s))
        return not done.is_alive() and self._error is None and self._closed and self._clean_exit

    def close(self, timeout_s: float = 5.0) -> bool:
        """Flush and close WITHOUT writing a final record (leaves run recoverable)."""
        with self._cond:
            if not self._closed:
                self._closing = True
                self._force_flush = True
                self._cond.notify_all()
            t = self._thread
        if threading.get_ident() == t.ident:
            return self._error is None
        t.join(max(0.0, timeout_s))
        return not t.is_alive() and self._closed and self._error is None and self._clean_exit
