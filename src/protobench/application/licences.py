"""The licences record (product spec 14.6): every shipped component with its licence."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

_ID_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
_FIELDS = ("id", "name", "group", "version", "licence", "copyright", "source", "used", "text")
GROUPS = ("program", "qt", "runtime", "system", "icons", "build")


class LicencesError(ValueError):
    """A refused licences record."""


@dataclass(frozen=True, slots=True)
class Component:
    """One component: ``packages`` are the Python distributions it covers, ``files`` the
    files of a Linux or Windows release folder (fnmatch patterns), ``text`` and ``extra_texts``
    licence text files under ``resources/licences``."""

    id: str
    name: str
    group: str
    version: str
    licence: str
    copyright: str
    source: str
    used: str
    text: str
    packages: tuple[str, ...]
    files: tuple[str, ...] = ()
    extra_texts: tuple[str, ...] = ()


def load_licences(data: bytes) -> tuple[Component, ...]:
    """Parse ``resources/licences.toml`` (``[[component]]`` tables)."""
    try:
        doc = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise LicencesError("syntax") from exc
    raw = doc.get("component")
    if not isinstance(raw, list):
        raise LicencesError("component")
    out: list[Component] = []
    seen: set[str] = set()
    for entry in raw:  # pyright: ignore[reportUnknownVariableType]
        if not isinstance(entry, dict):
            raise LicencesError("component")
        table: dict[str, object] = entry  # pyright: ignore[reportUnknownVariableType]
        values = [table.get(f) for f in _FIELDS]
        packages = table.get("packages", [])
        files = table.get("files", [])
        extra_texts = table.get("extra_texts", [])
        if (
            not all(isinstance(v, str) and v for v in values)
            or not isinstance(packages, list)
            or not isinstance(files, list)
            or not all(isinstance(f, str) and f for f in files)  # pyright: ignore[reportUnknownVariableType]
            or not isinstance(extra_texts, list)
            or not all(isinstance(t, str) and t for t in extra_texts)  # pyright: ignore[reportUnknownVariableType]
        ):
            raise LicencesError(str(table.get("id", "?")))
        texts = [str(v) for v in values]
        if not _ID_RE.fullmatch(texts[0]) or texts[2] not in GROUPS or texts[0] in seen:
            raise LicencesError(texts[0])
        if not all(isinstance(p, str) for p in packages):  # pyright: ignore[reportUnknownVariableType]
            raise LicencesError(texts[0])
        seen.add(texts[0])
        names = tuple(str(p).lower() for p in packages)  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        cid, name, group, version, licence, holder, source, used, text = texts
        patterns = tuple(str(f) for f in files)  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        extras = tuple(str(t) for t in extra_texts)  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        out.append(
            Component(
                cid,
                name,
                group,
                version,
                licence,
                holder,
                source,
                used,
                text,
                names,
                patterns,
                extras,
            )
        )
    return tuple(out)


def resolve_licence_text(root: Path, name: str) -> tuple[Path, str]:
    """A licence text's confined path and normalized name, or a refused record."""
    if (
        not name
        or "\\" in name
        or ":" in name
        or PurePosixPath(name).is_absolute()
        or PureWindowsPath(name).is_absolute()
        or PureWindowsPath(name).drive
    ):
        raise LicencesError(name)
    try:
        resolved_root = root.resolve()
        path = (resolved_root / name).resolve()
        relative = path.relative_to(resolved_root).as_posix()
    except (OSError, RuntimeError, ValueError) as exc:
        raise LicencesError(name) from exc
    return path, relative


def covered_packages(components: tuple[Component, ...]) -> frozenset[str]:
    """Normalised distribution names that have a record."""
    return frozenset(normalise(p) for c in components for p in c.packages)


def normalise(name: str) -> str:
    """PEP 503 name normalisation."""
    return re.sub(r"[-_.]+", "-", name).lower()
