"""Validation issues: message keys and arguments, never text."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class Level(StrEnum):
    """An error blocks the action (save, run, import), a warning does not."""

    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True, slots=True)
class Issue:
    """One finding: ``code`` is a translation key, ``args`` fill its placeholders."""

    code: str
    args: tuple[tuple[str, str], ...] = field(default=())
    level: Level = Level.ERROR
    path: str = ""

    def arguments(self) -> dict[str, str]:
        """Return ``args`` as a mapping for the formatter."""
        return dict(self.args)


def issue(code: str, path: str = "", level: Level = Level.ERROR, **args: object) -> Issue:
    """Build an :class:`Issue` with string arguments."""
    return Issue(code, tuple((k, str(v)) for k, v in sorted(args.items())), level, path)
