"""Bounded JSON input for portable connection files, before field decoding."""

from __future__ import annotations

import json
import math
import re
from typing import cast

MAX_BYTES = 16 * 1024 * 1024
MAX_TEXT_BYTES = 1024 * 1024
MAX_DEPTH = 64
MAX_NODES = 1_000_000
ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
_ID = re.compile(ID_PATTERN)

type Tree = dict[str, object]


def mapping(obj: object, path: str = "expected object") -> Tree:
    if not isinstance(obj, dict):
        raise ValueError(path)
    return cast(Tree, obj)


def items(obj: object, path: str = "expected list") -> list[object]:
    if not isinstance(obj, list):
        raise ValueError(path)
    return cast(list[object], obj)


def _pairs(pairs: list[tuple[str, object]]) -> Tree:
    result: Tree = {}
    for key, value in pairs:
        if key in result or len(key) > MAX_TEXT_BYTES:
            raise ValueError("duplicate or invalid key")
        result[key] = value
    return result


def secret_key(key: str) -> bool:
    return key.lower().endswith(("password", "passphrase", "private_key", "secret"))


def _count(
    obj: object, path: tuple[str, ...], alias_list: object = None, *, protocol: bool = False
) -> int:
    if len(path) > MAX_DEPTH:
        raise ValueError("depth")
    if isinstance(obj, dict):
        total = 1
        for key, value in cast(Tree, obj).items():
            child = (*path, "." + key)
            parameter_map = protocol and path[-1] in (".example", ".params", ".params_expr")
            if secret_key(key) or not (_ID if parameter_map else _KEY).fullmatch(key):
                raise ValueError("".join(child))
            total += _count(
                value,
                child,
                alias_list,
                protocol=protocol
                or child == ("$", ".protocol")
                and cast(Tree, obj).get("format") == "protobench.profile",
            )
        return total
    if isinstance(obj, list):
        return _count_list(cast(list[object], obj), path, obj is alias_list, protocol)
    _check_scalar(obj)
    return 1


def _count_list(values: list[object], path: tuple[str, ...], aliases: bool, protocol: bool) -> int:
    ids: set[str] = set()
    total = 1
    for index, value in enumerate(values):
        child = (*path, f"[{index}]")
        total += _count(value, child, protocol=protocol)
        # Protocol lists may be opaque. The protocol decoder validates record IDs.
        # Alias records have version-specific ID rules, checked by the file codec.
        if isinstance(value, dict) and not aliases and not protocol:
            key = cast(Tree, value).get("id")
            if not isinstance(key, str) or not _ID.fullmatch(key) or key in ids:
                raise ValueError("".join(child) + ".id")
            ids.add(key)
    return total


def _check_scalar(obj: object) -> None:
    if isinstance(obj, str):
        if len(obj.encode("utf-8")) > MAX_TEXT_BYTES:
            raise ValueError("text")
    elif isinstance(obj, int):
        if not -(2**63) <= obj < 2**64:
            raise ValueError("integer")
    elif not isinstance(obj, float) or not math.isfinite(obj):
        raise ValueError("null or nonfinite")


def _preflight(data: bytes) -> None:
    """Refuse large containers before allocating their members with json.loads."""
    if len(data) < MAX_NODES:
        return
    nodes = 1
    depth = 0
    quoted = escaped = False
    for byte in data:
        if escaped:
            escaped = False
        elif byte == 34:
            quoted = not quoted
        elif quoted:
            escaped = byte == 92
        elif byte in (91, 123):
            depth += 1
            if depth > MAX_DEPTH:
                raise ValueError("depth")
        elif byte in (93, 125):
            depth -= 1
        elif byte == 44:
            nodes += 1
            if nodes > MAX_NODES:
                raise ValueError("node limit")


def parse(data: bytes) -> Tree:
    if len(data) > MAX_BYTES:
        raise ValueError("file size")
    try:
        _preflight(data)
        tree = mapping(json.loads(data.decode("utf-8"), object_pairs_hook=_pairs))
        aliases = tree.get("aliases") if tree.get("format") == "protobench.aliases" else None
        if (
            _count(tree, ("$",), aliases, protocol=tree.get("format") == "protobench.protocol")
            > MAX_NODES
        ):
            raise ValueError("node limit")
        return tree
    except RecursionError as exc:
        raise ValueError("depth") from exc


def render(tree: Tree) -> bytes:
    data = json.dumps(tree, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(data) > MAX_BYTES:
        raise ValueError("file size")
    return data
