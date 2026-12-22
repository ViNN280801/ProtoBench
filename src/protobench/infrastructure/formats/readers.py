"""Bound input before constructing descendants. No YAML constructor sees a container."""

from __future__ import annotations

import json
import math
import re
import time
from dataclasses import dataclass
from types import ModuleType
from typing import Any

from protobench.domain.formats.descriptors import INT_MAX, INT_MIN, Tree
from protobench.domain.formats.document import FormatError, fail
from protobench.infrastructure.connection_tree import MAX_DEPTH, MAX_NODES, MAX_TEXT_BYTES


class Located(dict[str, Any]):
    """Only parser-owned dictionaries carry source coordinates."""

    __slots__ = ("lines", "indices")

    def __init__(self) -> None:
        super().__init__()
        self.lines: dict[str, int] = {}
        self.indices: dict[str, dict[str, Located]] | None = None

    def item(self, key: str, name: str) -> object:
        values: list[Any] = self[key]
        if self.indices is None:
            self.indices = {}
        if key not in self.indices:
            self.indices[key] = {
                v["id"]: v
                for v in values
                if isinstance(v, Located) and isinstance(v.get("id"), str)
            }
        if name in self.indices[key]:
            return self.indices[key][name]
        if name.isascii() and name.isdecimal() and len(name) < 10 and int(name) < len(values):
            return values[int(name)]
        return None


def location(tree: Tree, path: str) -> int:
    line = 1
    obj: Any = tree
    for part in path.split("."):
        if not isinstance(obj, Located):
            break
        key, _, index = part.partition("[")
        line = obj.lines.get(key, line)
        if index and isinstance(obj.get(key), list):
            obj = obj.item(key, index.rstrip("]"))
        else:
            obj = obj.get(key)
    return line


def check_text(text: str, path: str, line: int | None = None) -> None:
    if len(text) > MAX_TEXT_BYTES or len(text.encode()) > MAX_TEXT_BYTES:
        fail(path, "formats.limit", line)


@dataclass(slots=True)
class Budget:
    deadline: float
    nodes: int = 0

    @classmethod
    def start(cls) -> Budget:
        return cls(time.monotonic() + 8.0)

    def check_time(self) -> None:
        if time.monotonic() > self.deadline:
            fail("", "formats.limit")

    def count(self, depth: int, path: str, line: int | None = None) -> None:
        self.nodes += 1
        if (
            depth > MAX_DEPTH
            or self.nodes > MAX_NODES
            or self.nodes % 1024 == 0
            and time.monotonic() > self.deadline
        ):
            fail(path, "formats.limit", line)


def scalar(value: Any, path: str, line: int | None = None) -> None:
    if isinstance(value, str):
        check_text(value, path, line)
    elif isinstance(value, int):
        if not INT_MIN <= value <= INT_MAX:
            fail(path, "formats.value", line)
    elif not isinstance(value, float) or not math.isfinite(value):
        fail(path, "formats.value", line)


_SPACE = re.compile(r"[ \r\n\t]*")


class Json:
    """Use the stdlib scanner only for single tokens. Track lines on a diagnostic pass."""

    def __init__(self, text: str, budget: Budget, *, marks: bool = False):
        self.text = text
        self.budget = budget
        self.marks = marks
        self.cursor = 0
        self.decoder = json.JSONDecoder()
        self.path = ""
        self.line = 1

    def _next(self) -> str:
        match = _SPACE.match(self.text, self.cursor)
        assert match is not None
        if self.marks:
            self.line += self.text.count("\n", self.cursor, match.end())
        self.cursor = match.end()
        return self.text[self.cursor : self.cursor + 1]

    def read(self) -> Any:
        try:
            result = self._value(1, "")
            if self._next():
                fail("", "formats.syntax")
            return result
        except (ValueError, OverflowError) as exc:
            problem = exc.problem if isinstance(exc, FormatError) else None
            line = self.text.count("\n", 0, self.cursor) + 1
            if problem:
                raise FormatError(problem, line) from exc
            fail(self.path, "formats.syntax", line)

    def _token(self) -> Any:
        value, self.cursor = self.decoder.raw_decode(self.text, self.cursor)
        return value

    def _value(self, depth: int, path: str) -> Any:
        self.path = path
        self.budget.count(depth, path)
        ch = self._next()
        if ch == "{":
            return self._object(depth, path)
        if ch == "[":
            result: list[Any] = []
            self.cursor += 1
            if self._next() != "]":
                while True:
                    result.append(self._value(depth + 1, f"{path}[{len(result)}]"))
                    if self._next() != ",":
                        break
                    self.cursor += 1
            if self._next() != "]":
                fail(path, "formats.syntax")
            self.cursor += 1
            return result
        token = self._token()
        scalar(token, path)
        return token

    def _object(self, depth: int, path: str) -> Tree:
        result: Tree = Located() if self.marks else {}
        self.cursor += 1
        if self._next() != "}":
            while True:
                if self._next() != '"':
                    fail(path, "formats.syntax")
                key: str = self._token()
                check_text(key, path)
                here = f"{path}.{key[:128]}".lstrip(".")
                if key in result:
                    fail(here, "formats.duplicate")
                if isinstance(result, Located):
                    result.lines[key] = self.line
                if self._next() != ":":
                    fail(here, "formats.syntax")
                self.cursor += 1
                result[key] = self._value(depth + 1, here)
                if self._next() != ",":
                    break
                self.cursor += 1
        if self._next() != "}":
            fail(path, "formats.syntax")
        self.cursor += 1
        return result


class Yaml:
    """Consume parser events directly. Resolve plain scalars with SafeLoader's rules."""

    def __init__(self, text: str, budget: Budget, yaml: ModuleType):
        self.yaml = yaml
        self.budget = budget
        self.text = text
        self.path = ""
        self.line = 1
        self.loader: Any = None

    def read(self) -> Any:
        y = self.yaml
        try:
            self.loader = getattr(y, "CSafeLoader", y.SafeLoader)(self.text)
            self._event(y.StreamStartEvent)
            self._event(y.DocumentStartEvent)
            value = self._value(self._event(), 1, "")
            self._event(y.DocumentEndEvent)
            self._event(y.StreamEndEvent)
            return value
        except FormatError:
            raise
        except (y.YAMLError, ValueError, KeyError, OverflowError, IndexError) as exc:
            mark = getattr(exc, "problem_mark", None)
            fail(self.path, "formats.syntax", mark.line + 1 if mark else self.line)
        finally:
            if self.loader is not None:
                self.loader.dispose()

    def _event(self, want: Any = None) -> Any:
        event = self.loader.get_event()
        if event is None:
            fail(self.path, "formats.syntax", self.line)
        self.line = event.start_mark.line + 1
        if (
            want
            and not isinstance(event, want)
            or getattr(event, "anchor", None) is not None
            or getattr(event, "tag", None) is not None
        ):
            fail(self.path, "formats.syntax", self.line)
        return event

    def _scalar(self, event: Any) -> Any:
        y = self.yaml
        if not isinstance(event, y.ScalarEvent):
            fail(self.path, "formats.syntax", self.line)
        text = event.value
        check_text(text, self.path, self.line)
        tag = self.loader.resolve(y.ScalarNode, text, event.implicit)
        if tag == "tag:yaml.org,2002:str":
            return text
        if tag not in (
            "tag:yaml.org,2002:bool",
            "tag:yaml.org,2002:int",
            "tag:yaml.org,2002:float",
        ):
            fail(self.path, "formats.syntax", self.line)
        if ":" in text and len(text) > 128:
            fail(self.path, "formats.limit", self.line)
        node = y.ScalarNode(tag, text)
        value = self.loader.yaml_constructors[tag](self.loader, node)
        scalar(value, self.path, self.line)
        return value

    def _value(self, event: Any, depth: int, path: str) -> Any:
        self.path = path
        self.budget.count(depth, path, self.line)
        y = self.yaml
        if isinstance(event, y.SequenceStartEvent):
            values: list[Any] = []
            while not isinstance(child := self._event(), y.SequenceEndEvent):
                values.append(self._value(child, depth + 1, f"{path}[{len(values)}]"))
            return values
        if not isinstance(event, y.MappingStartEvent):
            return self._scalar(event)
        obj = Located()
        while not isinstance(token := self._event(), y.MappingEndEvent):
            key = self._scalar(token)
            if not isinstance(key, str):
                fail(path, "formats.key", self.line)
            here = f"{path}.{key[:128]}".lstrip(".")
            if key in obj:
                fail(here, "formats.duplicate", self.line)
            obj.lines[key] = self.line
            self.path = here
            obj[key] = self._value(self._event(), depth + 1, here)
        return obj
