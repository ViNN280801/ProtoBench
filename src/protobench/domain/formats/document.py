"""One descriptor decoder. All mutable containers end at this boundary."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Never, cast

from protobench.domain import expr
from protobench.domain.formats.aliases import ALIASES
from protobench.domain.formats.descriptors import (
    CHOICES,
    ID,
    KEY,
    RECORDS,
    SCALARS,
    UNIONS,
    Record,
    Tree,
)
from protobench.domain.validation import Issue, Level, issue


@dataclass(frozen=True, slots=True)
class Finding(Issue):
    source: str = ""
    line: int | None = None


class FormatError(ValueError):
    def __init__(self, problem: Issue, line: int | None = None, source: str = ""):
        self.problem = Finding(
            problem.code, problem.args, problem.level, problem.path or "$", source, line
        )
        super().__init__(self.problem)


def fail(path: str, code: str = "formats.value", line: int | None = None) -> Never:
    raise FormatError(issue(code, path), line)


type Frozen = str | int | float | Node | tuple[Frozen, ...]


@dataclass(frozen=True, slots=True)
class Node:
    descriptor: Record | None
    members: tuple[tuple[str, Frozen], ...]
    extras: tuple[tuple[str, Frozen], ...] = ()

    def tree(self, *, known_only: bool = False) -> Tree:
        """Independent editable copy, preserving the position of each extension."""

        def thaw(item: Frozen) -> Any:
            if isinstance(item, Node):
                return item.tree(known_only=known_only)
            if isinstance(item, tuple):
                return [thaw(i) for i in item]
            return item

        return {k: thaw(v) for k, v in (self.members if known_only else self.members + self.extras)}


def _opaque(value: object, path: str) -> Frozen:
    if isinstance(value, dict):
        obj = cast(Tree, value)
        if any(not re.fullmatch(KEY, k) for k in obj):
            fail(path, "formats.key")
        return Node(None, tuple((k, _opaque(obj[k], path)) for k in sorted(obj)))
    if isinstance(value, list):
        return tuple(_opaque(i, path) for i in cast(list[object], value))
    return cast(Frozen, value)


def _bool_type(kind: object) -> bool:
    return kind == "boolean" or (isinstance(kind, list) and "boolean" in kind)


def _matches(value: Any, spec: Tree) -> bool:
    if "const" in spec:
        return type(value) is type(spec["const"]) and value == spec["const"]
    if "enum" in spec:
        return any(type(item) is type(value) and item == value for item in spec["enum"])
    kind = spec["type"]
    if kind == "array":
        return isinstance(value, list)
    if isinstance(value, str):
        return (
            "string" in kind
            and spec.get("minLength", 0) <= len(value) <= spec.get("maxLength", len(value))
            and ("pattern" not in spec or re.fullmatch(spec["pattern"], value) is not None)
        )
    if isinstance(value, bool):
        return _bool_type(kind)
    if isinstance(value, int):
        return ("integer" in kind or "number" in kind) and spec.get(
            "minimum", value
        ) <= value <= spec.get("maximum", value)
    return isinstance(value, float) and "number" in kind


def select(shape: str, obj: Tree, path: str = "") -> Record:
    if shape in CHOICES:
        tag, cases = CHOICES[shape]
        discriminant = obj.get(tag)
        if not isinstance(discriminant, str) or discriminant not in cases:
            fail(f"{path}.{tag}".lstrip("."))
        shape = cases[discriminant]
    return RECORDS[shape]


class Decoder:
    def __init__(self, check_time: Callable[[], None]) -> None:
        self.check_time = check_time
        self.warnings: list[Issue] = []

    def record(self, obj: Tree, shape: str = "Document", path: str = "") -> Node:
        self.check_time()
        descriptor = select(shape, obj, path)
        if shape == "Props" and ("id" in obj or "kind" in obj):
            fail(path, "frame.error.patch")
        members: list[tuple[str, Frozen]] = []
        for f in descriptor.fields:
            here = f"{path}.{f.name}".lstrip(".")
            if f.name in obj:
                members.append((f.name, self.value(obj[f.name], f.shape, here)))
            elif f.required:
                fail(here, "formats.missing")
        extras: list[tuple[str, Frozen]] = []
        for key in sorted(obj.keys() - {f.name for f in descriptor.fields}):
            self.check_time()
            here = f"{path}.{key}".lstrip(".")
            if not re.fullmatch(KEY, key):
                fail(here, "formats.key")
            code = "formats.transport" if key == "x-transport" else "formats.unknown"
            self.warnings.append(issue(code, here, Level.WARNING))
            extras.append((key, _opaque(obj[key], here)))
        return Node(descriptor, tuple(members), tuple(extras))

    def _list(self, items: list[object], shape: str, path: str) -> tuple[Frozen, ...]:
        result: list[Frozen] = []
        ids: set[str] = set()
        if shape in ("Variant", "Reply") and not items:
            fail(path)
        for i, value in enumerate(items):
            if not isinstance(value, dict):
                fail(f"{path}[{i}]")
            obj = cast(Tree, value)
            key = obj.get("id")
            if not isinstance(key, str) or not re.fullmatch(ID, key) or key in ids:
                fail(f"{path}[{i}].id", "frame.error.identity")
            ids.add(key)
            result.append(self.record(obj, shape, f"{path}[{key}]"))
        return tuple(result)

    def value(self, value: Any, shape: str, path: str) -> Frozen:
        if shape.startswith("["):
            if not isinstance(value, list):
                fail(path)
            return self._list(cast(list[object], value), shape[1:-1], path)
        if shape in UNIONS:
            for name in UNIONS[shape]:
                if (
                    name in RECORDS
                    and isinstance(value, dict)
                    or name in SCALARS
                    and _matches(value, SCALARS[name])
                ):
                    return self.value(value, name, path)
            fail(path)
        if shape in SCALARS:
            return self._scalar(value, shape, path)
        if not isinstance(value, dict):
            fail(path)
        obj = cast(Tree, value)
        if not shape.startswith("{"):
            return self.record(obj, shape, path)
        if any(not re.fullmatch(ID, k) for k in obj):
            fail(path, "formats.key")
        return Node(
            None, tuple((k, self.value(obj[k], shape[1:-1], f"{path}.{k}")) for k in sorted(obj))
        )

    def _scalar(self, value: Any, shape: str, path: str) -> Frozen:
        spec = SCALARS[shape]
        if not _matches(value, spec):
            fail(path)
        if spec.get("type") == "array":
            inner = {"channels": "channel", "strings": "str", "ids": "id"}[shape]
            items = tuple(self.value(v, inner, f"{path}[{i}]") for i, v in enumerate(value))
            if (
                spec.get("uniqueItems")
                and len(set(items)) != len(items)
                or len(items) < spec.get("minItems", 0)
            ):
                fail(path)
            return items
        if shape == "algorithm" and value in ALIASES:
            self.warnings.append(
                issue("formats.alias", path, Level.WARNING, alias=value, name=ALIASES[value])
            )
            return ALIASES[value]
        if shape == "expr":
            try:
                expr.parse(value)
            except expr.ExprError as exc:
                raise FormatError(exc.to_issue(path)) from exc
        return cast(Frozen, value)
