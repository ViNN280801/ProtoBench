"""Strict, case-preserving interchange INI. No QSettings values or implicit defaults."""

from __future__ import annotations

import re
from collections.abc import Iterator
from configparser import ConfigParser
from functools import lru_cache
from io import StringIO
from typing import cast

from protobench.domain.formats.descriptors import CHOICES, ID, RECORDS, UNIONS, Tree
from protobench.domain.formats.document import FormatError, Node, fail, select
from protobench.infrastructure.connection_tree import MAX_DEPTH
from protobench.infrastructure.formats.readers import Budget, Json, Located, check_text


@lru_cache(maxsize=128)
def _children(shape: str) -> dict[str, str]:
    """Before a discriminator arrives, all possibilities agree on record-list paths."""
    if shape in CHOICES or "|" in shape:
        names = CHOICES[shape][1].values() if shape in CHOICES else shape.split("|")
        result: dict[str, str] = {}
        for name in names:
            for key, value in _children(name).items():
                if value in RECORDS and result.get(key, "").split("|")[0] in RECORDS:
                    result[key] += "|" + value
                elif key not in result or value in RECORDS or value in CHOICES or value in UNIONS:
                    result[key] = value
        return result
    if shape in UNIONS:
        return {k: v for name in UNIONS[shape] for k, v in _children(name).items()}
    if shape in RECORDS:
        return {f.name: f.shape for f in RECORDS[shape].fields}
    return {}


class _Items(list[Located]):
    def __init__(self) -> None:
        super().__init__()
        self.by_id: dict[str, Located] = {}


_PATH = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*")


class _Parser(ConfigParser):
    def __init__(self) -> None:
        super().__init__(
            interpolation=None, strict=True, empty_lines_in_values=False, delimiters=("=",)
        )

    def optionxform(self, optionstr: str) -> str:
        return str(optionstr)


def _check_name(name: str, line: int) -> None:
    # ConfigParser backtracks on long names. Check all components first.
    if name.count(".") >= MAX_DEPTH:
        fail(name[:128], "formats.syntax", line)
    for part in name.split("."):
        check_text(part, name[:128], line)
    if not _PATH.fullmatch(name):
        fail(name[:128], "formats.syntax", line)


class Ini:
    def __init__(self, text: str, budget: Budget):
        self.text = text
        self.budget = budget
        self.tree = Located()
        self.line = 0

    def _object(self, owner: Located, key: str) -> Located:
        if key not in owner:
            owner[key] = Located()
            owner.lines[key] = self.line
            self.budget.count(1, key, self.line)
        value = owner[key]
        if not isinstance(value, Located):
            fail(key, "formats.duplicate", self.line)
        return value

    def _item(self, owner: Located, key: str, name: str) -> Located:
        if key not in owner:
            owner[key] = _Items()
            owner.lines[key] = self.line
            self.budget.count(1, key, self.line)
        values = owner[key]
        if not isinstance(values, _Items) or not re.fullmatch(ID, name):
            fail(key, "formats.key", self.line)
        if name not in values.by_id:
            obj = Located()
            obj["id"] = name
            obj.lines["id"] = self.line
            values.append(obj)
            values.by_id[name] = obj
            self.budget.count(1, key, self.line)
            self.budget.count(1, key, self.line)
        return values.by_id[name]

    def _walk(self, obj: Located, shape: str, path: str, *, section: bool) -> tuple[Located, str]:
        parts = iter(path.split("."))
        for key in parts:
            child = _children(shape).get(key, "")
            if child.startswith("[") and section:
                shape = child[1:-1]
                obj = self._item(obj, key, next(parts, ""))
            elif child in RECORDS or child in CHOICES or _children(child) or child.startswith("{"):
                shape = child
                obj = self._object(obj, key)
            else:
                fail(path, "formats.key", self.line)
        return obj, shape

    def _entry(self, section: tuple[Located, str], key: str, raw: str) -> None:
        parent, _, leaf = key.rpartition(".")
        obj, _ = self._walk(*section, parent, section=False) if parent else section
        if leaf in obj:
            fail(key, "formats.duplicate", self.line)
        check_text(leaf, key, self.line)
        try:
            obj[leaf] = Json(raw, self.budget).read()
        except FormatError as exc:
            fail(key, exc.problem.code, self.line)
        obj.lines[leaf] = self.line

    def read(self, root: str = "Document") -> Tree:
        section: tuple[Located, str] | None = None
        # Strictly validate physical lines before ConfigParser can fold a continuation.
        headers: set[str] = set()
        fragment = _Parser()
        for line_number, raw in enumerate(StringIO(self.text, newline=None), 1):
            self.line = line_number
            line = raw.rstrip()
            if not line or line.lstrip().startswith(("#", ";")):
                continue
            header = line.startswith("[") and line.endswith("]")
            option, _, literal = line.partition("=")
            name = line[1:-1] if header else option.rstrip()
            _check_name(name, self.line)
            if not header and ("=" not in line or section is None):
                fail(name[:128], "formats.syntax", self.line)
            if header:
                if name == "DEFAULT" or name in headers:
                    fail(name, "formats.duplicate", self.line)
                section = (self.tree, root)
                if name != "file":
                    section = self._walk(*section, name, section=True)
                headers.add(name)
            else:
                assert section is not None
                # Read each assignment independently to avoid buffering hostile files.
                fragment.remove_section("file")
                fragment.read_string("[file]\n" + name + "=" + literal.lstrip())
                self._entry(section, name, fragment.get("file", name))
        return self.tree


def check_assignments(obj: Located, node: Node, path: str = "") -> None:
    """The selected descriptor decides which values must be inline, even for late tags."""
    for key, _ in node.extras:
        if isinstance(obj[key], (Located, _Items)):
            fail(f"{path}.{key}".lstrip("."), "formats.key", obj.lines[key])
    for key, member in node.members:
        value = obj[key]
        here = f"{path}.{key}".lstrip(".")
        if isinstance(member, Node) and value:
            if not isinstance(value, Located):
                fail(here, "formats.value", obj.lines[key])
            check_assignments(value, member, here)
        if isinstance(member, tuple) and member and isinstance(member[0], Node):
            if not isinstance(value, _Items):
                fail(here, "formats.value", obj.lines[key])
            for item, child in zip(value, member, strict=True):
                check_assignments(item, cast(Node, child), f"{here}[{item['id']}]")


def _has_sections(shape: str, obj: Tree) -> bool:
    return any(f.shape.startswith("[") and obj.get(f.name) for f in select(shape, obj).fields)


class _Section:
    def __init__(self, prefix: str, is_item: bool):
        self.prefix = prefix
        self.is_item = is_item
        self.leaves: Tree = {}
        self.nested: list[tuple[str, Tree, str, bool]] = []

    def flatten(self, node: Tree, record: str, base: str = "") -> None:
        fields = {f.name: f.shape for f in select(record, node).fields}
        for key, value in node.items():
            name = base + key
            child = fields.get(key, "")
            if key == "id" and not base and self.is_item:
                continue
            if child.startswith("[") and value:
                for item in value:
                    self.nested.append((f"{name}.{item['id']}", item, child[1:-1], True))
            elif child and isinstance(value, dict):
                self._object(name, cast(Tree, value), child)
            else:
                self.leaves[name] = value

    def _object(self, name: str, obj: Tree, child: str) -> None:
        if child.startswith("{"):
            if not obj:
                self.leaves[name] = {}
            for key, value in obj.items():
                self.leaves[f"{name}.{key}"] = value
            return
        if child in UNIONS:
            child = next(k for k in UNIONS[child] if k in RECORDS)
        if (not self.prefix and "." not in name and name != "app") or _has_sections(child, obj):
            self.nested.append((name, obj, child, False))
        elif obj:
            self.flatten(obj, child, name + ".")
        else:
            self.leaves[name] = {}


def sections(
    tree: Tree, shape: str = "Document", prefix: str = "", is_item: bool = False
) -> Iterator[tuple[str, Tree]]:
    section = _Section(prefix, is_item)
    section.flatten(tree, shape)
    if section.leaves or is_item or not section.nested:
        yield prefix or "file", section.leaves
    for key, obj, child, item in section.nested:
        yield from sections(obj, child, f"{prefix}.{key}".lstrip("."), item)
