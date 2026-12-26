"""Pure early JSON and YAML step-limit pre-check for experiment open."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from typing import Any, cast

from protobench.domain.formats.descriptors import EXPERIMENT_KIND
from protobench.domain.model.experiment_preflight import (
    MAX_CLEANUP_STEPS,
    MAX_DEPTH,
    MAX_STEPS,
)
from protobench.domain.validation import Issue, issue

MAX_JSON_BYTES = 16 * 1024 * 1024
_LEAF_KINDS = frozenset(("send", "wait", "wait_frame", "settle", "set", "record", "prompt", "log"))


def _as_list(value: object) -> list[object] | None:
    return cast("list[object]", value) if isinstance(value, list) else None


def _as_dict(value: object) -> dict[object, object] | None:
    return cast("dict[object, object]", value) if isinstance(value, dict) else None


_CONTAINER_KINDS = frozenset(("loop", "if", "parallel"))


def _push_parallel(
    mapping: dict[object, object],
    next_depth: int,
    stack: list[tuple[object, int]],
    descend: bool,
) -> bool:
    branches = _as_list(mapping.get("branches"))
    if branches is None:
        return False
    for branch in reversed(branches):
        branch_map = _as_dict(branch)
        if branch_map is None:
            return False
        sub = _as_list(branch_map.get("steps"))
        if sub is None:
            return False
        if descend:
            stack.extend((c, next_depth) for c in reversed(sub))
    return True


def _push_children(
    mapping: dict[object, object],
    kind: object,
    next_depth: int,
    stack: list[tuple[object, int]],
    descend: bool,
) -> bool:
    if kind == "parallel":
        return _push_parallel(mapping, next_depth, stack, descend)
    if kind == "loop":
        child = _as_list(mapping.get("steps"))
        if child is None:
            return False
        if descend:
            stack.extend((c, next_depth) for c in reversed(child))
        return True
    then_list = _as_list(mapping.get("then"))
    else_list = _as_list(mapping.get("else", []))
    if then_list is None or else_list is None:
        return False
    if descend:
        stack.extend((c, next_depth) for c in reversed(else_list))
        stack.extend((c, next_depth) for c in reversed(then_list))
    return True


def _simulate_program(items: list[object], start_count: int) -> int | None:
    count = start_count
    stack: list[tuple[object, int]] = [(item, 1) for item in reversed(items)]
    while stack:
        item, depth = stack.pop()
        if not isinstance(item, dict):
            return None
        mapping = cast("dict[object, object]", item)
        kind = mapping.get("kind")
        count += 1
        if kind in _CONTAINER_KINDS:
            descend = count <= MAX_STEPS and depth <= MAX_DEPTH
            if not _push_children(mapping, kind, depth + 1, stack, descend):
                return None
        elif kind not in _LEAF_KINDS:
            return None
    return count


def count_program_steps(program: list[Any]) -> int | None:
    return _simulate_program(program, 0)


def _official_step_count(root: dict[object, object], program: list[object]) -> int | None:
    roles = _as_list(root.get("roles"))
    if roles is None:
        return None
    cleanup_lists: list[list[object]] = []
    for role in roles:
        rmap = _as_dict(role)
        if rmap is None:
            return None
        if "cleanup" not in rmap:
            continue
        cmap = _as_dict(rmap.get("cleanup"))
        if cmap is None:
            return None
        csteps = _as_list(cmap.get("steps"))
        if csteps is None or len(csteps) > MAX_CLEANUP_STEPS:
            return None
        cleanup_lists.append(csteps)
    cleanup_count = 0
    for csteps in cleanup_lists:
        for cs in csteps:
            csmap = _as_dict(cs)
            if csmap is None:
                return None
            kind = csmap.get("kind")
            if kind in ("send", "log") or (kind == "wait" and csmap.get("duration_ms") is not None):
                cleanup_count += 1
            else:
                return None
    return _simulate_program(program, cleanup_count)


def json_step_limit_issue(data: bytes) -> Issue | None:
    try:
        text = data.decode("utf-8")
        tree: object = json.loads(text)
    except (ValueError, RecursionError):
        return None
    root = _as_dict(tree)
    if root is None or root.get("format") != EXPERIMENT_KIND:
        return None
    program = _as_list(root.get("program"))
    if program is None:
        return None
    count = _official_step_count(root, program)
    if count is not None and count > MAX_STEPS:
        return issue("experiment.limit", "program", name="steps", count=count, maximum=MAX_STEPS)
    return None


_YAML_PROGRAM_RE = re.compile(r"(?m)^program:[ \t]*(?:#[^\n]*)?(?:\r?\n|\Z)")
_YAML_FIRST_LINE_RE = re.compile(r"(?m)^[ \t]*[^# \t\r\n]")
_YAML_FIRST_ITEM_RE = re.compile(r"(?m)^([ ]{0,64})-(?=[ \t\r]|$)")


@lru_cache(maxsize=64)
def _yaml_end_re(indent: int) -> re.Pattern[str]:
    body = " " * indent + r"(?:\.\.\.|(?![-# \t\r\n])|-(?![ \t\r\n]))"
    if indent:
        body = r" {0,%d}[^\s#]|" % (indent - 1) + body
    return re.compile(r"\n(?:" + body + ")")


@lru_cache(maxsize=64)
def _yaml_item_patterns(indent: int) -> tuple[str, re.Pattern[str]]:
    marker = "\n" + " " * indent + "-"
    key = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
    valid = r"[ \t]+" + key + r":(?=[ \t\r]|$)|[ \t]*(?:#|$)"
    return marker, re.compile(marker + "(?!" + valid + ")", re.MULTILINE)


def _yaml_direct_item_count(text: str, start: int) -> int | None:
    line = _YAML_FIRST_LINE_RE.search(text, start)
    if line is None:
        return 0
    # Bound the indent before creating or caching indent-specific patterns.
    first = _YAML_FIRST_ITEM_RE.match(text, line.start())
    if first is None:
        return None
    indent = len(first.group(1))
    # Include the preceding newline so every item has the same literal prefix.
    block_start = first.start() - 1
    end_match = _yaml_end_re(indent).search(text, block_start)
    end = end_match.start() if end_match is not None else len(text)
    # The block ends before any same-indent dash without a separator.
    marker, invalid_item = _yaml_item_patterns(indent)
    count = text.count(marker, block_start, end)
    if count > MAX_STEPS and invalid_item.search(text, block_start, end):
        return None
    return count


def yaml_step_limit_issue(data: bytes) -> Issue | None:
    """Return ``experiment.limit`` only when direct root ``program`` items exceed ``MAX_STEPS``.

    Sound necessary-condition bound, not a YAML parser: every valid program item adds at
    least one step, so ``total >= N_items`` and ``N_items > MAX_STEPS`` always exceeds the
    official limit. Flow ``program: [...]`` values, non-root/indented root keys, repeated
    root ``program:`` lines, tags, anchors, aliases and non-mapping item starts fall back
    (``None``) to the full parser. Nested-only over-limit programs also fall through.
    """
    if len(data) > MAX_JSON_BYTES:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    # A quoted scalar may span unindented lines that look like keys or items.
    # Leave those documents to the full parser, including quoted keys.
    if "'" in text or '"' in text:
        return None
    match = _YAML_PROGRAM_RE.search(text)
    if match is None or _YAML_PROGRAM_RE.search(text, match.end()) is not None:
        return None
    count = _yaml_direct_item_count(text, match.end())
    if count is not None and count > MAX_STEPS:
        return issue("experiment.limit", "program", name="steps", count=count, maximum=MAX_STEPS)
    return None
