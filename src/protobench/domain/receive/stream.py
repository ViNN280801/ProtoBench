"""Bounded incremental framing of one peer's input, independent of read boundaries."""

from dataclasses import dataclass
from time import thread_time_ns
from typing import Protocol

from protobench.domain.checksums import Rejected
from protobench.domain.model.layout import MAX_FRAME
from protobench.domain.model.types import Invalid
from protobench.domain.receive.fields import BlockValue
from protobench.domain.receive.decoder import Reading, response
from protobench.domain.receive.settings import (
    DEFAULT_GAP_MS,
    ReceivePlan,
    length_width,
    Marker,
    target,
)
from protobench.domain.validation import Issue, issue


@dataclass(frozen=True, slots=True)
class Received:
    wire: bytes
    logical: bytes
    t_ns: int
    problem: Issue | None = None
    blocks: tuple[Reading, ...] = ()
    matches: bool = False
    values: tuple[BlockValue, ...] = ()
    command_id: str | None = None
    unsolicited: bool = False
    decoded_response: bool = False


class Framer(Protocol):
    @property
    def at_boundary(self) -> bool: ...
    @property
    def due_ns(self) -> int | None: ...
    def feed(self, data: bytes, t_ns: int, *, complete: bool = True) -> list[Received]: ...
    def poll(self, t_ns: int) -> list[Received]: ...
    def finish(self, t_ns: int) -> list[Received]: ...


class _Marker:
    """KMP. O(m) space and preprocessing, O(n) across n stream bytes including overlaps."""

    def __init__(self, marker: Marker):
        self._marker = marker
        self.data = marker.data
        self.index = 0

    def found(self, c: int) -> bool:
        if not self.data:
            return False
        self.index = self._marker.advance(self._marker.back, self.index, c)
        if self.index < len(self.data):
            return False
        self.index = 0
        return True


class _Terminator(_Marker):
    """A wire marker cannot start on the substitute of an escape pair.

    Track pair alignment only for bytes ruled out by KMP. Its unmatched
    prefix is already stored in the marker, even while discarding overruns.
    Unescaping and reporting malformed pairs still happen after framing.
    """

    def __init__(self, plan: ReceivePlan):
        super().__init__(plan.delimiter)
        self._start = plan.window.start
        self._escape = plan.guard_escape
        self._trailer = plan.trailer
        self._minimum = plan.fixed - self._start - plan.window.suffix if self._trailer else 0
        self.reset()

    def reset(self) -> None:
        self.index = 0
        self._literal = self._start
        self._remaining = self._minimum
        self._pending = False
        self._matches = 0

    def _consume(self, c: int) -> None:
        if self._literal:
            self._literal -= 1
            return
        if self._trailer and not self._remaining:
            self._matches = self._trailer.advance(self._matches, c, not self._pending)
        self._pending = not self._pending and c == self._escape
        if not self._pending and self._remaining > 0:
            self._remaining -= 1

    def _inside_pair(self) -> bool:
        # A real literal trailer may itself end in the escape byte. Only
        # accept it if it fits and started at a complete body byte boundary.
        return self._pending and not (
            self._trailer and self._matches.bit_length() == self._trailer.size
        )

    def preamble(self, data: bytes) -> None:
        if self._escape is not None:
            for c in data:
                self._consume(c)

    def _fallback(self) -> None:
        keep = self._marker.back[self.index - 1]
        for i in range(self.index - keep):
            self._consume(self.data[i])
        self.index = keep

    def found(self, c: int) -> bool:
        if self._escape is not None:
            while self.index and self.data[self.index] != c:
                self._fallback()
                while self.index and self._inside_pair():
                    self._fallback()
            if not self.index and (self._inside_pair() or self.data[0] != c):
                self._consume(c)
                return False
        return super().found(c)


class Deframer:
    """Use one instance per peer and connection. Time stamps are monotonic nanoseconds.

    O(cap) retained bytes. Marker scans are linear, plus one bitset update per
    byte for an extra unstuffed trailer. Regex searches share one CPU budget.
    """

    def __init__(self, plan: ReceivePlan, *, datagram: bool = False):
        self.plan = plan
        self.errors = 0
        self.stopped = False
        r = self._r = plan.settings.receive
        self._cap = r.max_frame or MAX_FRAME
        self._logical_mode = r.mode in ("length", "fixed")
        self._message = (datagram or plan.message) and r.mode in (None, "none")
        self._gap = (
            (r.gap_ms or DEFAULT_GAP_MS) * 1_000_000
            if (r.mode in (None, "none", "idle") and not self._message)
            else 0
        )
        self._sync = _Marker(plan.prefix)
        self._end = _Terminator(plan)
        self._wire = bytearray()
        self._logical = bytearray()
        scheme = plan.window.scheme
        self._back = {y: x for x, y in scheme.table} if scheme else {}
        self._last = 0
        self._reset()

    def _reset(self, *, discard: bool = False) -> None:
        self._wire.clear()
        self._logical.clear()
        self._pending = False
        self._discard = discard
        self._skip_pos = 0
        if not discard:
            self._end.reset()
        self._sync.index = 0
        self._size = self._r.size if self._r.mode == "fixed" else None
        self._budget = min(self._r.timeout_ms or 100, 100) * 1_000_000

    @property
    def at_boundary(self) -> bool:
        """No pending wire bytes, sync prefix, discard or terminal failure."""
        return not (self._wire or self._sync.index or self._discard or self.stopped)

    @property
    def due_ns(self) -> int | None:
        if self._gap and (self._wire or self._discard or self._sync.index):
            return self._last + self._gap
        return None

    def _decode(self) -> bytes:
        w = self.plan.window
        if self._logical_mode:
            return bytes(self._logical)
        if not w.scheme:
            return bytes(self._wire)
        stop = w.stop(len(self._wire))
        if w.start > stop:
            raise Invalid(issue("receive.error.length"))
        data = w.scheme.remove(self._wire[w.start : stop])
        if isinstance(data, Rejected):
            raise Invalid(data.issues[0])
        return bytes(self._wire[: w.start]) + data + bytes(self._wire[stop:])

    def _emit(self, t: int, problem: Issue | None = None, *, discard: bool = False) -> Received:
        readings: tuple[Reading, ...] = ()
        matches = False
        data = bytes(self._logical)
        if problem is None:
            try:
                data = self._decode()
                if not self.plan.framing_only:
                    readings, matches = response(self.plan, data)
            except Invalid as exc:
                problem = exc.problem
        result = Received(bytes(self._wire), data, t, problem, readings, matches)
        if problem:
            self.errors += 1
        self._reset(discard=discard)
        return result

    def _escaped(self, c: int) -> int | None:
        w = self.plan.window
        if w.scheme and w.start <= len(self._logical) < w.stop(self._size):
            if self._pending:
                self._pending = False
                if c not in self._back:
                    raise Invalid(issue("receive.error.escape"))
                return self._back[c]
            if c == w.scheme.escape:
                self._pending = True
                return None
        return c

    def _logical_byte(self, c: int) -> bool:
        byte = self._escaped(c)
        if byte is None:
            return False
        # Each logical byte consumed at least one wire byte, already checked against cap.
        self._logical.append(byte)
        n = len(self._logical)
        r = self._r
        if self._size is None and n == (r.offset or 0) + length_width(r):
            self._size = target(r, self._logical, self.plan.settings.byte_order or "big")
            w = self.plan.window
            if self._size - w.suffix < max(w.start, n if n > w.start else 0):
                raise Invalid(issue("receive.error.length"))
        return n == self._size

    def _regex(self, t: int) -> Received | None:
        search = self.plan.search
        assert search is not None
        before = thread_time_ns()
        try:
            done = search(bytes(self._wire), self._budget / 1e9)
            self._budget -= thread_time_ns() - before
            if self._budget <= 0:
                raise TimeoutError
        except TimeoutError:
            self.stopped = True
            return self._emit(t, issue("receive.error.timeout"))
        except Invalid as exc:
            self.stopped = True
            return self._emit(t, exc.problem)
        if done:
            return self._emit(t)
        if len(self._wire) == self._cap:
            # With a sync, search for a fresh prefix starting at the very next byte.
            self.stopped = not self._sync.data
            return self._emit(t, issue("receive.error.limit"))
        return None

    def _reject_logical(self, t: int, problem: Issue) -> Received:
        # Without a preamble there is no other boundary to seek. Count through
        # the rejected frame without storing bytes, including a split escape.
        pos, size, pending = len(self._logical), self._size, self._pending
        bad = self._emit(t, problem)
        if problem.code == "receive.error.escape":
            pos += 1
        if not self._sync.data and size is not None and pos < size:
            self._discard = True
            self._skip_pos, self._size, self._pending = pos, size, pending
        elif not self._sync.data and size is None and problem.code == "receive.error.limit":
            # Overrun inside an undecoded length has no trustworthy next boundary.
            self.stopped = True
        return bad

    def _skip(self, c: int) -> None:
        if not self._logical_mode:
            if self._end.found(c):
                self._reset()
            return
        w = self.plan.window
        if (
            not self._pending
            and w.scheme
            and c == w.scheme.escape
            and w.start <= self._skip_pos < w.stop(self._size)
        ):
            self._pending = True
            return
        self._pending = False
        self._skip_pos += 1
        if self._skip_pos == self._size:
            self._reset()

    def _put(self, c: int, t: int) -> Received | None:
        if self._discard:
            self._skip(c)
            return None
        if len(self._wire) >= self._cap:
            return self._emit(t, issue("receive.error.limit"), discard=not self._end.found(c))
        self._wire.append(c)
        if self._logical_mode:
            try:
                done = self._logical_byte(c)
            except Invalid as exc:
                return self._reject_logical(t, exc.problem)
            if done:
                return self._emit(t)
            if len(self._wire) >= self._cap:
                return self._reject_logical(t, issue("receive.error.limit"))
        elif self.plan.search:
            return self._regex(t)
        elif self._end.found(c):
            return self._emit(t)
        return None

    def _next(self, c: int, t: int) -> Received | None:
        if self._sync.data and not self._wire and not self._discard:
            if not self._sync.found(c):
                return None
            # Replay the preamble as a unit. A delimiter inside it cannot close
            # a frame. Logical size and stuffing still include these bytes.
            self._wire.extend(self._sync.data)
            if self._logical_mode:
                try:
                    for i, byte in enumerate(self._wire, 1):
                        if self._logical_byte(byte):
                            if i < len(self._wire):
                                raise Invalid(issue("receive.error.length"))
                            return self._emit(t)
                except Invalid as exc:
                    return self._emit(t, exc.problem)
                if len(self._wire) == self._cap:
                    return self._reject_logical(t, issue("receive.error.limit"))
            elif self.plan.search:
                return self._regex(t)
            else:
                self._end.preamble(self._sync.data)
            return None
        return self._put(c, t)

    def feed(self, data: bytes, t_ns: int, *, complete: bool = True) -> list[Received]:
        """Message boundaries only apply to mode none. Empty stream reads are polls."""
        frames = self.poll(t_ns)
        if data:
            self._last = t_ns
        for c in data:
            if self.stopped:
                break
            frame = self._next(c, t_ns)
            if frame:
                frames.append(frame)
        if self._message and complete:
            if self._discard:
                self._reset()
            elif self._sync.data and not self._wire:
                frames.extend(self.finish(t_ns))
            else:
                frames.append(self._emit(t_ns))
        return frames

    def poll(self, t_ns: int) -> list[Received]:
        """Called on worker timer ticks even if no more bytes arrive."""
        due = self.due_ns
        if due is not None and t_ns >= due:
            if self._wire:
                return [self._emit(due)]
            return self.finish(due)
        return []

    def finish(self, t_ns: int) -> list[Received]:
        """Close or deadline. A partial frame is evidence, never a reply."""
        if self._sync.index:
            self._wire.extend(self._sync.data[: self._sync.index])
        if self._wire:
            return [self._emit(t_ns, issue("receive.error.incomplete"))]
        self._reset()
        return []
