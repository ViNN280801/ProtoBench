"""Explicit one-version steps on private copies. Version zero was never a protocol."""

import re
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import cast

from protobench.domain.formats.descriptors import KIND, SCALARS, Tree
from protobench.domain.formats.document import FormatError, fail
from protobench.domain.validation import Issue, Level, issue


@dataclass(frozen=True, slots=True)
class Migration:
    apply: Callable[[Tree], None]
    message: str


STEPS: Mapping[int, Migration] = {}


def rename(obj: Tree, old: str, new: str) -> None:
    if old in obj:
        if new in obj:
            fail(new, "formats.duplicate")
        obj[new] = obj.pop(old)


def migrate(
    obj: Tree, current: int, steps: Mapping[int, Migration], *, kind: str = KIND
) -> tuple[Tree, tuple[Issue, ...]]:
    version = obj.get("format_version")
    if obj.get("format") != kind:
        fail("format")
    if type(version) is not int or version <= 0:
        fail("format_version")
    app = obj.get("app")
    writer = cast(Tree, app).get("version") if isinstance(app, dict) else None
    if not isinstance(writer, str) or not re.fullmatch(SCALARS["writer"]["pattern"], writer):
        fail("app.version")
    if version > current:
        raise FormatError(issue("formats.future", "format_version", version=version, writer=writer))
    if version == current:
        return obj, ()
    result = deepcopy(obj)
    report: list[Issue] = []
    for previous in range(version, current):
        step = steps.get(previous)
        if step is None:
            fail("format_version", "formats.migration")
        step.apply(result)
        result["format_version"] = previous + 1
        report.append(
            issue(
                step.message,
                "format_version",
                Level.WARNING,
                previous=previous,
                current=previous + 1,
            )
        )
    return result, tuple(report)
