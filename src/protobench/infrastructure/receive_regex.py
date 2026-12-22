"""Lazy regex adapter. A match timeout alone does not bound compilation."""

from types import ModuleType
from typing import Protocol, cast
from collections.abc import Callable

from protobench.domain.model.types import Invalid
from protobench.domain.receive.settings import MAX_PATTERN, MAX_TIMEOUT_MS, Search
from protobench.domain.validation import issue


class _Match(Protocol):
    def start(self) -> int: ...
    def end(self) -> int: ...


class _Pattern(Protocol):
    def search(self, data: bytes, /, *, timeout: float) -> _Match | None: ...


def _class_end(data: bytes, i: int) -> int:
    # A leading ] is a literal, likewise after the negation character.
    i += data[i : i + 1] == b"^"
    i += data[i : i + 1] == b"]"
    while i < len(data):
        if data[i] == ord("]"):
            return i
        if data[i] == ord("\\"):
            i += 1
        i += 1
    raise ValueError


def _group(data: bytes, i: int) -> None:
    if data.startswith(b"(?", i):
        j = i + 2
        while j < len(data) and data[j] in b"ism":
            j += 1
        if j == len(data) or data[j] not in b":=!)":
            raise ValueError


def _guard(data: bytes) -> None:
    """Bound nesting and counted expansion. No recursion, verbose or fuzzy syntax."""
    i = 0
    sizes = [0]
    last = 1
    while i < len(data):
        c = data[i]
        weight = 1
        if c == ord("\\"):
            i += 1
        elif c == ord("["):
            i = _class_end(data, i + 1)
        elif c == ord("("):
            _group(data, i)
            if len(sizes) >= 32:
                raise ValueError
            sizes.append(0)
        elif c == ord(")"):
            if len(sizes) == 1:
                raise ValueError
            weight = sizes.pop()
        elif c == ord("{"):
            stop = data.index(b"}", i)
            counts = data[i + 1 : stop].split(b",")
            if len(counts) > 2 or any(v and not v.isdigit() for v in counts):
                raise ValueError
            repeat = max(int(v or b"1") for v in counts)
            weight = last * max(1, repeat)
            sizes[-1] -= last
            i = stop
        sizes[-1] += weight
        if sizes[-1] > 65536:
            raise ValueError
        last = weight
        i += 1


def _failure() -> Invalid:
    return Invalid(issue("receive.error.regex", "receive.pattern"))


def compile_pattern(pattern: str, timeout_ms: int, *, load: Callable[[str], ModuleType]) -> Search:
    """UTF-8 literals in a byte pattern. Invalid wire bytes never enter a text decoder."""
    if not 0 < len(pattern) <= MAX_PATTERN or not 0 < timeout_ms <= MAX_TIMEOUT_MS:
        raise _failure()
    engine: ModuleType = load("regex")
    try:
        data = pattern.encode()
        _guard(data)
        compiled = cast(_Pattern, engine.compile(data, cache_pattern=False))
    except (engine.error, ValueError, OverflowError, RecursionError, MemoryError) as exc:
        raise _failure() from exc

    def search(data: bytes, remaining: float) -> bool:
        match = compiled.search(data, timeout=min(remaining, timeout_ms / 1000, 0.1))
        if match is None:
            return False
        if match.start() == match.end():
            raise _failure()
        return True

    try:
        search(b"", 0.1)
    except TimeoutError as exc:
        raise _failure() from exc
    return search
