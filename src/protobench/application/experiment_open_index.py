"""Pure early JSON step-limit pre-check for experiment open."""

from __future__ import annotations

import json
from typing import Any, cast

from protobench.domain.formats.descriptors import EXPERIMENT_KIND
from protobench.domain.model.experiment_preflight import MAX_STEPS
from protobench.domain.validation import Issue, issue

MAX_JSON_BYTES = 16 * 1024 * 1024


def _as_list(value: object) -> list[object] | None:
    return cast("list[object]", value) if isinstance(value, list) else None


def _as_dict(value: object) -> dict[object, object] | None:
    return cast("dict[object, object]", value) if isinstance(value, dict) else None


def count_program_steps(program: list[Any]) -> int:
    total = 0
    stack: list[list[object]] = [list(program)]
    while stack:
        items = stack.pop()
        total += len(items)
        for item in items:
            mapping = _as_dict(item)
            if mapping is None:
                continue
            for key in ("steps", "then", "else"):
                child = _as_list(mapping.get(key))
                if child is not None:
                    stack.append(child)
            branches = _as_list(mapping.get("branches"))
            if branches is not None:
                for branch in branches:
                    branch_map = _as_dict(branch)
                    if branch_map is None:
                        continue
                    sub = _as_list(branch_map.get("steps"))
                    if sub is not None:
                        stack.append(sub)
    return total


def json_step_limit_issue(data: bytes) -> Issue | None:
    try:
        tree: object = json.loads(data)
    except (ValueError, RecursionError):
        return None
    root = _as_dict(tree)
    if root is None or root.get("format") != EXPERIMENT_KIND:
        return None
    program = _as_list(root.get("program"))
    if program is None:
        return None
    count = count_program_steps(program)
    if count > MAX_STEPS:
        return issue("experiment.limit", "program", name="steps", count=count, maximum=MAX_STEPS)
    return None
