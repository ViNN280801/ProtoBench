"""Deterministic device with prebuilt replies and elapsed-time state transitions."""

from bisect import bisect_right
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from protobench_storage.formats.document import fail
from protobench_transports.network import MAX_DATAGRAM
from protobench_transports.simulator.device import MAX_IO, Perfect, payload


@dataclass(frozen=True, slots=True)
class Reply:
    data: bytes
    delay_ns: int
    count: int
    next_state: str | None


type Responses = dict[tuple[bytes, str], dict[int, Reply]]


class _Requests:
    """Aho-Corasick for exact wire samples. A hit consumes its entire frame.

    Any sample contained in another would trigger before the longer sample
    could be unambiguously recognized. Such sets require message boundaries.
    """

    def __init__(self, requests: set[bytes]):
        self._edges: list[dict[int, int]] = [{}]
        self._matches: dict[int, bytes] = {}
        self.position = 0
        for request in requests:
            pos = 0
            for c in request:
                child = self._edges[pos].setdefault(c, len(self._edges))
                if child == len(self._edges):
                    if child >= 131072:
                        fail("rules", "formats.limit")
                    self._edges.append({})
                pos = child
            self._matches[pos] = request
        self._fallback = [0] * len(self._edges)
        queue = deque(self._edges[0].values())
        budget = MAX_IO
        while queue:
            pos = queue.popleft()
            suffix = self._fallback[pos]
            if (pos in self._matches and self._edges[pos]) or suffix in self._matches:
                fail("rules", "formats.duplicate")
            for c, child in self._edges[pos].items():
                target = suffix
                while target and c not in self._edges[target]:
                    budget -= 1
                    if budget < 0:
                        fail("rules", "formats.limit")
                    target = self._fallback[target]
                self._fallback[child] = self._edges[target].get(c, 0)
                queue.append(child)

    def feed(self, data: bytes) -> Iterator[bytes]:
        for c in data:
            while self.position and c not in self._edges[self.position]:
                self.position = self._fallback[self.position]
            self.position = self._edges[self.position].get(c, 0)
            if hit := self._matches.get(self.position):
                self.position = 0
                yield hit


class ProtocolDevice(Perfect):
    """Message writes match exactly. A stream link enables incremental matching."""

    def __init__(self, responses: Responses, initial: str):
        super().__init__()
        self._responses = {
            key: (sorted(choices), choices.copy()) for key, choices in responses.items()
        }
        self._initial = self._state = initial
        self._since = 0
        self._stream: _Requests | None = None
        self._elapsed_ns: Callable[[], int] = lambda: 0

    def disconnect(self) -> None:
        self.discard()
        if self._stream is not None:
            self._stream.position = 0

    def attach_clock(self, monotonic_ns: Callable[[], int], origin_ns: int) -> None:
        self._elapsed_ns = lambda: monotonic_ns() - origin_ns

    def reset(self) -> None:
        self.disconnect()
        super().reset()
        self._state = self._initial
        self._since = self._elapsed_ns()

    def validate_datagram(self) -> None:
        for (request, _), (_, choices) in self._responses.items():
            if len(request) > MAX_DATAGRAM or any(
                len(reply.data) > MAX_DATAGRAM for reply in choices.values()
            ):
                fail("rules", "formats.limit")

    def validate_stream(self) -> None:
        if self._stream is None:
            self._stream = _Requests({request for request, _ in self._responses})

    def consume_stream(self, data: bytes, now_ns: int, ready_ns: int = 0) -> None:
        self.validate_stream()
        assert self._stream is not None
        for frame in self._stream.feed(payload(data)):
            self.consume(frame, now_ns, ready_ns)

    def consume(self, data: bytes, now_ns: int, ready_ns: int = 0) -> None:
        choices = self._responses.get((payload(data), self._state))
        if choices:
            thresholds, replies = choices
            index = bisect_right(thresholds, now_ns - self._since)
            if index:
                rule = replies[thresholds[index - 1]]
                if rule.data:
                    due = max(now_ns, ready_ns) + rule.delay_ns
                    self.add_response(rule.data, due, copies=rule.count)
                if rule.next_state is not None:
                    self._state = rule.next_state
                    self._since = now_ns
        super().consume(data, now_ns, ready_ns)
