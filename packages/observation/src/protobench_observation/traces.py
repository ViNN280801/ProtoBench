"""Version 1 read-only device traces and import of ProtoBench exchange JSONL.

Each segment is independently readable. A rolling CRC32 on each JSON line
detects accidental corruption and reordering. A sealed footer distinguishes
a complete recording from the recoverable prefix of an interrupted one.
"""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable, Sized
from dataclasses import fields, replace
import errno
import json
from math import isfinite
import os
from pathlib import Path
from secrets import token_hex
import shutil
import stat
from tempfile import TemporaryDirectory
from threading import Condition, Thread
from typing import BinaryIO, cast
from zlib import crc32

from protobench_observation.exchange import MIB, FrameDecode, Progress, Record
from protobench_observation.observation import Source, Trace
from protobench_core import ChannelKind
from protobench_frames.expr import Value
from protobench_frames import BlockValue
from protobench_frames.receive.fields import MAX_FRAME_NODES

type _Object = dict[str, object]
type _Pending = tuple[bytes, int, bool]
_MAX_LINE = 8 * MIB
_MIN_BLOCK_JSON = len(b'["","","",0,0,0,"","",true]')
_MAX_FRAMES = 4096
_MAX_ARGS = 256
_MAX_RECORDS = 200_000
_MAX_RETAINED = 128 * MIB
_MAX_PARTS = 1_000
_FOOTER_SPACE = 128


def _object(value: object) -> _Object:
    if not isinstance(value, dict):
        raise ValueError("expected object")
    return cast(_Object, value)


def _unique(pairs: list[tuple[str, object]]) -> _Object:
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate key")
    return value


def _check_count(items: Sized, limit: int) -> None:
    if len(items) > limit:
        raise ValueError("too many items")


def _items(value: object, limit: int) -> list[object]:
    if not isinstance(value, list):
        raise ValueError("expected list")
    items = cast(list[object], value)
    _check_count(items, limit)
    return items


def _text(value: object, limit: int = 8192) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError("expected bounded text")
    value.encode("utf-8")
    return value


def _integer(value: object, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value < 1 << 63:
        raise ValueError("invalid integer")
    return value


def _flag(value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError("expected boolean")
    return value


def _direction(value: object) -> str:
    direction = _text(value)
    if direction not in ("rx", "tx", "event"):
        raise ValueError("invalid direction")
    return direction


def _bytes(value: object) -> bytes:
    text = _text(value, _MAX_LINE)
    result = bytes.fromhex(text)
    if len(text) != 2 * len(result):
        raise ValueError("invalid hexadecimal")
    return result


def _value(value: object) -> Value:
    if isinstance(value, str):
        return _text(value, _MAX_LINE)
    if isinstance(value, int) or (isinstance(value, float) and isfinite(value)):
        return value
    return _bytes(_object(value)["hex"])


def _block(block: BlockValue) -> list[object]:
    data = block.value
    return [
        _text(block.id),
        _text(block.path),
        _text(block.kind),
        _integer(block.start),
        _integer(block.end, block.start),
        {"hex": data.hex()} if isinstance(data, bytes) else _value(data),
        block.raw.hex(),
        None if block.unit is None else _text(block.unit),
        _flag(block.field),
    ]


def _decode_blocks(values: object) -> tuple[BlockValue, ...]:
    result: list[BlockValue] = []
    for item in _items(values, MAX_FRAME_NODES):
        key, path, kind, start, end, value, raw, unit, field = _items(item, 9)
        data, payload = _value(value), _bytes(raw)
        result.append(
            BlockValue(
                _text(key),
                _text(path),
                _text(kind),
                _integer(start),
                _integer(end, _integer(start)),
                payload if data == payload else data,
                payload,
                None if unit is None else _text(unit),
                _flag(field),
            )
        )
    return tuple(result)


def _decode_frames(values: object) -> tuple[FrameDecode, ...]:
    result: list[FrameDecode] = []
    for item in _items(values, _MAX_FRAMES):
        command, unsolicited, blocks, problem, ref = _items(item, 5)
        result.append(
            FrameDecode(
                None if command is None else _text(command),
                _flag(unsolicited),
                _decode_blocks(blocks),
                _text(problem),
                None if ref is None else _integer(ref),
            )
        )
    return tuple(result)


def _wire(r: Record) -> _Object:
    _check_count(r.args, _MAX_ARGS)
    _check_count(r.raw, _MAX_LINE // 2)
    return {
        "seq": _integer(r.seq),
        "mono_ns": _integer(r.mono_ns),
        "wall_ns": _integer(r.wall_ns),
        "channel": ChannelKind(r.channel),
        "direction": _direction(r.direction),
        "hex": r.raw.hex(),
        "length": len(r.raw),
        "peer": _text(r.peer),
        "local": _text(r.local),
        "tx_ref": None if r.tx_ref is None else _integer(r.tx_ref),
        "event": _text(r.event),
        "args": [(_text(k), _text(v)) for k, v in r.args],
        "error": _flag(r.error),
        "tls": _flag(r.tls),
        "elapsed": _integer(r.elapsed, -(1 << 63)),
        "delta": _integer(r.delta, -(1 << 63)),
    }


def _check_decoded_size(r: Record) -> None:
    _check_count(r.frames, _MAX_FRAMES)
    # A response can contain many more fields than frames. Bound each field list
    # by the decoder budget and reject large repeated payloads before hex expansion.
    remaining = _MAX_LINE - sum(len(f.command_id or "") + len(f.problem) for f in r.frames)
    if remaining < 0:
        raise ValueError("trace row too long")
    for values in (r.decoded, *(f.decoded for f in r.frames)):
        _check_count(values, MAX_FRAME_NODES)
        remaining -= len(values) * _MIN_BLOCK_JSON
        for block in values:
            remaining -= 2 * len(block.raw) + len(block.id) + len(block.path) + len(block.kind)
            if block.unit:
                remaining -= len(block.unit)
            if isinstance(block.value, bytes):
                remaining -= 2 * len(block.value)
            elif isinstance(block.value, str):
                remaining -= len(block.value)
            if remaining < 0:
                raise ValueError("trace row too long")


def _decoded(r: Record) -> _Object:
    _check_decoded_size(r)
    return {
        "command_id": None if r.command_id is None else _text(r.command_id),
        "unsolicited": _flag(r.unsolicited),
        "problem": _text(r.problem),
        "decoded": [_block(v) for v in r.decoded],
        "frames": [
            [
                None if f.command_id is None else _text(f.command_id),
                _flag(f.unsolicited),
                [_block(v) for v in f.decoded],
                _text(f.problem),
                None if f.tx_id is None else _integer(f.tx_id),
            ]
            for f in r.frames
        ],
    }


def _encode_record(r: Record) -> _Object:
    return _wire(r) | _decoded(r)


def _annotation(r: Record) -> _Object:
    return {"annotate": r.seq, "wire_crc": crc32(_json(_wire(r))), **_decoded(r)}


def _decode_record(row: _Object, session: str) -> Record:
    direction = _direction(row["direction"])
    raw = _bytes(row["hex"])
    if len(raw) != _integer(row["length"]):
        raise ValueError("inconsistent length")
    ref, command = row["tx_ref"], row["command_id"]
    args = tuple(
        (_text(k), _text(v)) for k, v in (_items(a, 2) for a in _items(row["args"], _MAX_ARGS))
    )
    return Record(
        session,
        _integer(row["seq"]),
        _integer(row["mono_ns"]),
        _integer(row["wall_ns"]),
        ChannelKind(_text(row["channel"])),
        direction,
        raw,
        _text(row["peer"]),
        _text(row["local"]),
        None if ref is None else _integer(ref),
        _text(row["event"]),
        args,
        _flag(row["error"]),
        _flag(row["tls"]),
        _integer(row["elapsed"], -(1 << 63)),
        _integer(row["delta"], -(1 << 63)),
        None if command is None else _text(command),
        _flag(row["unsolicited"]),
        _decode_blocks(row["decoded"]),
        _text(row["problem"]),
        _decode_frames(row["frames"]),
    )


def _part_path(path: Path, index: int) -> Path:
    return path if index == 1 else path.with_name(f"{path.stem}.{index:03d}{path.suffix}")


def _json(value: _Object) -> bytes:
    data = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    if len(data) + 10 > _MAX_LINE:
        raise ValueError("trace row too long")
    return data


class _Segment:
    """Exclusive, user-private output. Leave the prefix unsealed on I/O failure."""

    def __init__(self, path: Path, source: Source, token: str, part: int, filtered: bool) -> None:
        self._path = _part_path(path, part)
        self._header = _json(
            {
                "format": "pbtrace",
                "version": 1,
                "id": token,
                "part": part,
                "source": {f.name: _text(getattr(source, f.name)) for f in fields(Source)},
                "filtered": _flag(filtered),
            }
        )
        self._crc = self.count = self.size = 0
        self._stream: BinaryIO | None = None

    @property
    def minimum_bytes(self) -> int:
        return len(self._header) + _FOOTER_SPACE + 10

    def __enter__(self) -> _Segment:
        if shutil.disk_usage(self._path.parent).free < self.minimum_bytes:
            raise OSError("no space for trace")
        self._stream = open(
            self._path, "xb", buffering=0, opener=lambda p, flags: os.open(p, flags, 0o600)
        )
        try:
            self.write(self._header)
        except BaseException:
            self._stream.close()
            raise
        return self

    def __exit__(self, *args: object) -> None:
        if self._stream is not None:
            self._stream.close()

    def write(self, body: bytes) -> None:
        self._crc = crc32(body, self._crc)
        data = f"{self._crc:08x} ".encode() + body + b"\n"
        if self._stream is None or self._stream.write(data) != len(data):
            raise OSError("short trace write")
        self.size += len(data)

    def seal(self, *, lost: int = 0, incomplete: bool = False, more: bool = False) -> None:
        self.write(
            _json({"count": self.count, "incomplete": incomplete, "lost": lost, "next": more})
        )
        if self._stream is not None:
            os.fsync(self._stream.fileno())


def _write_snapshot(path: Path, trace: Trace) -> None:
    # Unlike a rolling recording, an exported snapshot must fit in one reader view.
    _check_count(trace.records, _MAX_RECORDS)
    lost = _integer(trace.lost)
    incomplete = _flag(trace.incomplete) or lost > 0
    retained = 0
    with _Segment(path, trace.source, token_hex(16), 1, trace.filtered) as segment:
        for record in trace.records:
            if record.session != trace.source.session:
                raise ValueError("different session")
            data = _json(_encode_record(record))
            retained += record.memory_cost + len(data) + 10
            if retained > _MAX_RETAINED:
                raise ValueError("snapshot exceeds trace reader budget")
            segment.write(data)
            segment.count += 1
        segment.seal(lost=lost, incomplete=incomplete)


def _publish_posix(staged: Path, target: Path) -> None:
    try:
        os.link(staged, target)
        return
    except OSError as exc:
        if exc.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS, errno.EXDEV):
            raise
    # Volumes without hard links still allow exclusive creation. An I/O error
    # during this copy leaves a recoverable prefix, as in a rolling recording.
    with (
        staged.open("rb") as source,
        open(target, "xb", buffering=0, opener=lambda p, flags: os.open(p, flags, 0o600)) as output,
    ):
        while chunk := source.read(MIB):
            if output.write(chunk) != len(chunk):
                raise OSError("short trace write")
        os.fsync(output.fileno())


def export_trace(path: Path, trace: Trace) -> None:
    """Validate and seal a snapshot before publication. Never replace another file.

    On POSIX filesystems without hard links, a failed copy may leave a prefix
    in the newly created file. Complete rows can be recovered with read_trace.
    """
    with TemporaryDirectory(dir=path.parent) as folder:
        staged = Path(folder) / "snapshot"
        _write_snapshot(staged, trace)
        if os.name == "nt":
            staged.rename(path)  # Windows rename refuses existing destinations.
        else:
            _publish_posix(staged, path)


class TraceWriter:
    """Nonblocking producer with one disk worker. Queued cost includes in-flight writes."""

    def __init__(
        self,
        path: Path,
        source: Source,
        *,
        segment_bytes: int = 64 * MIB,
        segments: int = 10,
        queue_bytes: int = 16 * MIB,
    ) -> None:
        if not 1 <= segments <= _MAX_PARTS or min(segment_bytes, queue_bytes) <= 0:
            raise ValueError("invalid trace limits")
        self._path = path
        self._source = source
        self._segment_bytes = segment_bytes
        self._segments = segments
        self._budget = queue_bytes
        self._pending = 0
        self._lost = 0
        self._submitted = 0
        self._stop = False
        self._status = "done"
        self._queue: deque[tuple[Record, int, bool]] = deque()
        self._recent: OrderedDict[int, None] = OrderedDict()
        self._condition = Condition()
        self._progress = Progress()
        self._worker = Thread(target=self._run, name="observation-writer", daemon=True)
        self._worker.start()

    @property
    def progress(self) -> Progress:
        return self._progress

    @property
    def lost(self) -> int:
        return self._lost

    def offer(self, record: Record) -> None:
        self._enqueue(record, False)

    def annotate(self, record: Record) -> None:
        """Append a metadata update only for a previously submitted physical row."""
        self._enqueue(record, True)

    def _enqueue(self, record: Record, annotation: bool) -> None:
        with self._condition:
            if self._stop:
                return
            if annotation and (
                record.session != self._source.session or record.seq not in self._recent
            ):
                return
            cost = record.memory_cost
            if not annotation:
                self._submitted += 1
            if self._pending + cost > self._budget or record.session != self._source.session:
                self._stop = True
                self._status = "overflow" if record.session == self._source.session else "io_error"
                self._lost += int(not annotation)
            else:
                if not annotation:
                    self._recent[record.seq] = None
                    self._recent.move_to_end(record.seq)
                    if len(self._recent) > _MAX_RECORDS:
                        self._recent.popitem(last=False)
                self._queue.append((record, cost, annotation))
                self._pending += cost
            self._condition.notify()

    def stop(self) -> None:
        with self._condition:
            if not self._stop:
                self._stop = True
                p = self._progress
                self._progress = Progress("stopping", p.confirmed, p.segment)
                self._condition.notify()

    def wait(self, timeout: float) -> bool:
        self._worker.join(timeout)
        return not self._worker.is_alive()

    def _next(self) -> _Pending | None:
        with self._condition:
            self._condition.wait_for(lambda: self._stop or self._queue)
            if not self._queue:
                return None
            row, cost, annotation = self._queue.popleft()
        body = _annotation(row) if annotation else _encode_record(row)
        return _json(body), cost, annotation

    def _fill(self, segment: _Segment, index: int, pending: _Pending | None) -> _Pending | None:
        with self._condition:
            state = "stopping" if self._stop else "writing"
            self._progress = Progress(state, self._progress.confirmed, index)
        item = pending or self._next()
        has_data = False
        while item is not None:
            data, cost, annotation = item
            if segment.size + len(data) + 10 + _FOOTER_SPACE > self._segment_bytes:
                if has_data and index < self._segments:
                    segment.seal(more=True)
                    return item
                with self._condition:
                    self._stop = True
                    self._status = "limit"
                    self._lost = self._submitted - self._progress.confirmed
                break
            segment.write(data)
            has_data = True
            segment.count += int(not annotation)
            with self._condition:
                self._pending -= cost
                if not annotation:
                    self._progress = Progress(
                        self._progress.state, self._progress.confirmed + 1, index
                    )
            item = self._next()
        segment.seal(lost=self._lost, incomplete=self._status != "done")
        return None

    def _run(self) -> None:
        try:
            token = token_hex(16)
            pending: _Pending | None = None
            for index in range(1, self._segments + 1):
                segment = _Segment(self._path, self._source, token, index, False)
                if segment.minimum_bytes > self._segment_bytes:
                    self._status = "limit"
                    break
                with segment:
                    pending = self._fill(segment, index, pending)
                if pending is None:
                    break
        except (OSError, ValueError, OverflowError):
            self._status = "io_error"
        finally:
            with self._condition:
                self._stop = True
                self._queue.clear()
                self._recent.clear()
                self._lost = self._submitted - self._progress.confirmed
                self._progress = Progress(
                    self._status, self._progress.confirmed, self._progress.segment
                )


def open_trace(path: Path) -> BinaryIO:
    """Open an existing regular file and verify its identity before consuming any data."""
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("expected regular trace file")
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    stream = open(path, "rb", opener=lambda p, mode: os.open(p, mode | flags))
    try:
        if not os.path.samestat(before, os.fstat(stream.fileno())):
            raise ValueError("trace changed while opening")
    except BaseException:
        stream.close()
        raise
    return stream


def _payload(line: bytes) -> _Object:
    return _object(json.loads(line.decode("utf-8"), object_pairs_hook=_unique))


class _Reader:
    def __init__(self, cancelled: Callable[[], bool]) -> None:
        self.cancelled = cancelled
        self.source: Source | None = None
        self.records: list[Record] = []
        self._positions: dict[int, int] = {}
        self.incomplete = False
        self.filtered = False
        self.lost = 0
        self._token = ""
        self._size = 0
        self._crc = 0

    def _line(self, stream: BinaryIO) -> bytes:
        if self.cancelled():
            raise ValueError("trace read cancelled")
        line = stream.readline(_MAX_LINE + 1)
        if len(line) > _MAX_LINE:
            raise ValueError("oversized trace row")
        return line

    def _unpack(self, line: bytes) -> _Object:
        body = line[9:-1]
        self._crc = crc32(body, self._crc)
        if not line.endswith(b"\n") or line[:9] != f"{self._crc:08x} ".encode():
            raise ValueError("damaged trace")
        return _payload(body)

    def _retain(self, row: Record, line: bytes) -> bool:
        self._size += row.memory_cost + len(line)
        if self._size > _MAX_RETAINED or len(self.records) >= _MAX_RECORDS:
            self.incomplete = True
            return False
        self._positions[row.seq] = len(self.records)
        self.records.append(row)
        return True

    def _apply(self, data: _Object, line: bytes) -> bool:
        allowed = {
            "annotate",
            "wire_crc",
            "command_id",
            "unsolicited",
            "decoded",
            "frames",
            "problem",
        }
        if data.keys() != allowed:
            raise ValueError("unexpected annotation field")
        pos = self._positions.get(_integer(data["annotate"]))
        if pos is None:
            if self.incomplete:
                return True  # Opened a later segment without its preceding rows.
            raise ValueError("annotation without a record")
        row = self.records[pos]
        if _integer(data["wire_crc"]) != crc32(_json(_wire(row))):
            raise ValueError("annotation does not match the original record")
        command = data["command_id"]
        updated = replace(
            row,
            command_id=None if command is None else _text(command),
            unsolicited=_flag(data["unsolicited"]),
            decoded=_decode_blocks(data["decoded"]),
            frames=_decode_frames(data["frames"]),
            problem=_text(data["problem"]),
        )
        self._size += len(line) + updated.memory_cost - row.memory_cost
        if self._size > _MAX_RETAINED:
            self.incomplete = True
            return False
        self.records[pos] = updated
        return True

    def _legacy(self, stream: BinaryIO, line: bytes) -> None:
        # Exchange JSONL has neither a device descriptor nor a final integrity marker.
        self.incomplete = True
        while line:
            data = _payload(line)
            session = _text(data["session"])
            if self.source is None:
                self.source = Source(session, session)
            if self.source.session != session:
                raise ValueError("mixed sessions")
            mono = _integer(data["mono_ns"])
            data.update(
                args=[list(p) for p in _object(data["args"]).items()],
                elapsed=mono - self.records[0].mono_ns if self.records else 0,
                delta=mono - self.records[-1].mono_ns if self.records else 0,
                command_id=None,
                decoded=[],
                frames=[],
                unsolicited=False,
                problem="",
                length=len(_text(data["hex"], _MAX_LINE)) // 2,
            )
            if not self._retain(_decode_record(data, self.source.session), line):
                return
            line = self._line(stream)

    def _header(self, line: bytes, index: int) -> Source:
        self._crc = 0
        header = self._unpack(line)
        if header["format"] != "pbtrace" or _integer(header["version"]) != 1:
            raise ValueError("unknown trace version")
        part = _integer(header["part"], 1)
        token = _text(header["id"], 32)
        if len(token) != 32 or part > _MAX_PARTS:
            raise ValueError("invalid trace identifier")
        filtered = _flag(header["filtered"])
        data = _object(header["source"])
        data.setdefault("coverage", "")
        source = Source(**{field.name: _text(data[field.name]) for field in fields(Source)})
        if self.source is None:
            self.source = source
            self._token = token
            self.filtered = filtered
            self.incomplete = part != 1
        elif (token, part, source, filtered) != (self._token, index, self.source, self.filtered):
            raise ValueError("mismatched trace continuation")
        return self.source

    def _segment(self, stream: BinaryIO, index: int, header: bytes) -> bool:
        source = self._header(header, index)
        start = len(self.records)
        while True:
            line = self._line(stream)
            if not line.endswith(b"\n"):
                self.incomplete = True
                return False
            data = self._unpack(line)
            if "count" in data:
                if _integer(data["count"]) != len(self.records) - start or stream.read(1):
                    raise ValueError("invalid trace footer")
                self.lost += _integer(data["lost"])
                self.incomplete |= _flag(data["incomplete"]) or self.lost > 0
                return _flag(data["next"]) and not self.incomplete
            if "annotate" in data:
                if not self._apply(data, line):
                    return False
            elif not self._retain(_decode_record(data, source.session), line):
                return False

    def read(self, path: Path) -> Trace:
        for index in range(1, _MAX_PARTS + 1):
            try:
                stream = open_trace(_part_path(path, index))
            except FileNotFoundError:
                if index == 1:
                    raise
                self.incomplete = True
                break
            with stream:
                first = self._line(stream)
                if index == 1 and first.lstrip().startswith(b"{"):
                    self._legacy(stream, first)
                    break
                if index > 1 and not first.endswith(b"\n"):
                    self.incomplete = True
                    break
                if not self._segment(stream, index, first):
                    break
        else:
            raise ValueError("too many trace segments")
        if self.source is None:
            raise ValueError("empty trace")
        incomplete = (
            self.incomplete
            or bool(self.source.coverage)
            or any(
                row.event in ("observation.lost", "observation.interrupted") for row in self.records
            )
        )
        return Trace(self.source, tuple(self.records), incomplete, self.filtered, self.lost)


def read_trace(path: Path, cancelled: Callable[[], bool] = lambda: False) -> Trace:
    """Read on a worker thread. Never accept a continuation path from the file."""
    try:
        return _Reader(cancelled).read(path)
    except (KeyError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("invalid trace data") from exc
