"""Independent bounded files. Only the daemon writer touches the filesystem."""

from __future__ import annotations
import csv
import json
import os
import re
import struct
from secrets import token_hex
from collections import deque
from datetime import datetime, UTC
from io import StringIO
from dataclasses import replace
from pathlib import Path
from threading import Condition, Thread
from typing import BinaryIO, Protocol

from protobench_observation.exchange import (
    FORMATS,
    TIMES,
    VIEWS,
    Capture,
    Progress,
    Record,
    display_bytes,
)
from protobench_core import ChannelKind
from protobench_observation import pcapng

_FIELDS = (
    "session",
    "seq",
    "wall_ns",
    "mono_ns",
    "channel",
    "direction",
    "kind",
    "local",
    "peer",
    "tx_ref",
    "event",
    "args",
    "error",
    "tls",
    "hex",
    "values",
)


def _csv_formula_risky(text: str) -> bool:
    return text.startswith(("\t", "\r", "\n")) or text.lstrip().startswith(("=", "+", "-", "@"))


def safe_csv_text(text: str) -> str:
    cleaned = text.lstrip("\ufeff")
    if _csv_formula_risky(cleaned):
        return "'" + cleaned
    bare = cleaned.lstrip("\x00\ufeff")
    if bare != cleaned and _csv_formula_risky(bare):
        return "'" + bare
    return cleaned


class Translate(Protocol):
    """Translate an event key and its named fields for text output."""

    def __call__(self, key: str, /, **args: str) -> str: ...


class Translator(Protocol):
    """Compatibility for callers passing a translation catalogue with a t method."""

    def t(self, key: str, /, **args: str) -> str: ...


def _event_text(row: Record, translator: Translate | Translator | None) -> str:
    if translator is None:
        return " ".join((row.event, *(f"{k}={v}" for k, v in row.args)))
    translate = translator if callable(translator) else translator.t
    try:
        return translate(row.event, **dict(row.args))
    except Exception as exc:
        # The background writer must report a failed export if the callback fails.
        raise ValueError("event translation failed") from exc


def _check_text_options(view: str, clock: str, precision: int) -> None:
    if view not in VIEWS or clock not in TIMES:
        raise ValueError("invalid text format")
    if type(precision) is not int or not 0 <= precision <= 9:
        raise ValueError("invalid timestamp precision")


def serialize(
    r: Record,
    fmt: str,
    view: str = "hex",
    clock: str = "absolute",
    precision: int = 6,
    translator: Translate | Translator | None = None,
) -> bytes:
    if fmt not in FORMATS:
        raise ValueError("unknown export format")
    if fmt == "bin":
        return r.raw
    if fmt == "pcapng":
        return pcapng.packet(r)
    if fmt == "txt":
        _check_text_options(view, clock, precision)
        if r.event:
            payload = _event_text(r, translator)
            payload = payload.replace("\r", "\\r").replace("\n", "\\n")
        else:
            payload = display_bytes(r.raw, view)
        prefix = f"{r.stamp(clock, precision)} {r.session} {r.channel}"
        return f"{prefix} {r.direction} {r.peer} {payload}\n".encode()
    fields: tuple[object, ...] = (
        r.session,
        r.seq,
        r.wall_ns,
        r.mono_ns,
        r.channel,
        r.direction,
        r.kind,
        r.local,
        r.peer,
        r.tx_ref,
        r.event,
        dict(r.args),
        r.error,
        r.tls,
        r.raw.hex(),
        {},
    )
    if fmt == "jsonl":
        return (json.dumps(dict(zip(_FIELDS, fields, strict=True))) + "\n").encode()
    line = StringIO(newline="")
    csv.writer(line).writerow(safe_csv_text(str(f)) if f is not None else "" for f in fields)
    return line.getvalue().encode()


class _Limit(Exception):
    pass


class Writer:
    """One producer and one consumer. The condition is never held over any I/O."""

    def __init__(self, options: Capture, translator: Translate | Translator | None = None) -> None:
        if options.fmt not in FORMATS or not re.fullmatch("[A-Za-z0-9_-]{1,64}", options.session):
            raise ValueError("bad file name")
        self._options = options
        self._translator = translator
        self._queue: deque[tuple[Record, int]] = deque()
        self._bytes = 0
        self._stop = False
        self._failure = ""
        self._condition = Condition()
        self._stream: BinaryIO | None = None
        self._size = 0
        self._kind = options.channel
        self._progress = Progress()
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        self._prefix = f"protobench_{options.session}_{stamp}_{token_hex(4)}"
        self._thread = Thread(target=self._run, daemon=True, name="exchange-writer")
        self._thread.start()

    @property
    def progress(self) -> Progress:
        return self._progress

    def offer(self, record: Record) -> None:
        with self._condition:
            if self._stop:
                return
            cost = record.memory_cost
            if self._bytes + cost > self._options.queue_bytes:
                self._stop = True
                self._failure = "overflow"
            else:
                self._queue.append((record, cost))
                self._bytes += cost
            self._condition.notify()

    def stop(self) -> None:
        with self._condition:
            self._stop = True
            self._condition.notify()

    def wait(self, timeout: float) -> bool:
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def _next(self) -> Record | None:
        with self._condition:
            self._condition.wait_for(lambda: self._queue or self._stop)
            if not self._queue:
                return None
            record, cost = self._queue.popleft()
            self._bytes -= cost
            return record

    def _open(self, kind: ChannelKind) -> None:
        o = self._options
        segment = self._progress.segment + 1
        if segment > o.segments:
            raise _Limit
        self._kind = kind
        prefix = b""
        label = ""
        if o.fmt == "csv":
            prefix = (",".join(_FIELDS) + "\r\n").encode()
        if o.fmt == "pcapng":
            prefix = pcapng.header(kind)
            if kind != ChannelKind.ETHERNET:
                label = "-reconstructed"
        if o.tls:
            label += "-plaintext"
        folder = Path(o.folder)
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = folder / f"{self._prefix}_seg{segment:03}{label}.{o.fmt}"
        self._stream = open(path, "xb", buffering=0, opener=_private)
        self._size = 0
        self._write(prefix)
        self._progress = Progress("active", self._progress.confirmed, segment)

    def _write(self, data: bytes) -> None:
        assert self._stream is not None
        if len(data) + self._size > self._options.segment_bytes:
            raise ValueError("record too large")
        if self._stream.write(data) != len(data):
            raise OSError("short write")
        self._stream.flush()
        self._size += len(data)

    def _save(self, record: Record) -> None:
        o = self._options
        if record.tls and not o.tls:
            raise ValueError("plaintext not confirmed")
        data = serialize(record, o.fmt, o.view, o.clock, o.precision, self._translator)
        if (o.fmt == "pcapng" and record.channel != self._kind) or self._size + len(
            data
        ) > o.segment_bytes:
            self._close()
            self._open(record.channel)
        self._write(data)
        self._progress = Progress("active", record.seq, self._progress.segment)

    def _close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.close()

    def _run(self) -> None:
        status = "invalid"
        try:
            options = self._options
            if options.fmt == "txt":
                _check_text_options(options.view, options.clock, options.precision)
            try:
                snapshot = options.snapshot
                self._open(snapshot[0].channel if snapshot else self._kind)
                if snapshot is not None:
                    for r in snapshot:
                        self._save(r)
                else:
                    while (record := self._next()) is not None:
                        self._save(record)
            finally:
                self._close()
            status = "done"
        except _Limit:
            status = "limit"
        except (OSError, OverflowError):
            status = "io_error"
        except (ValueError, struct.error):
            status = "invalid"
        finally:
            with self._condition:
                self._stop = True
                self._queue.clear()
                self._options = replace(self._options, snapshot=None)
                self._progress = Progress(
                    self._failure or status, self._progress.confirmed, self._progress.segment
                )


def _private(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)
