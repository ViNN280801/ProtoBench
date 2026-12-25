"""Bundled starter program manifest entries and library item records."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from protobench.domain.model.experiment import ExperimentDocument

PROGRAM_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
DIGEST = re.compile(r"^[a-f0-9]{64}$")
_PATH_PART = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*")


@dataclass(frozen=True, slots=True)
class LibraryProgramEntry:
    key: str
    version: str
    digest: str
    relative: str


@dataclass(frozen=True, slots=True)
class ProgramLibraryItem:
    entry: LibraryProgramEntry
    model: ExperimentDocument
    digest: str


def entry_key_matches(key: str) -> bool:
    return PROGRAM_ID.fullmatch(key) is not None


def _valid_relative(path: str) -> bool:
    return len(path) <= 512 and all(
        _PATH_PART.fullmatch(part) is not None and not part.endswith(".")
        for part in path.split("/")
    )


def _program_entry(raw: object) -> LibraryProgramEntry:
    if not isinstance(raw, dict):
        raise ValueError("program manifest entry must be an object")
    item = cast("Mapping[str, object]", raw)
    if item.get("kind") != "program":
        raise ValueError("program manifest entry kind must be 'program'")
    key = item.get("id")
    version = item.get("version")
    digest = item.get("digest")
    path = item.get("path")
    if (
        not isinstance(key, str)
        or not isinstance(version, str)
        or not isinstance(digest, str)
        or not isinstance(path, str)
        or not entry_key_matches(key)
        or len(version) > 128
        or DIGEST.fullmatch(digest) is None
        or not _valid_relative(path)
    ):
        raise ValueError("invalid program manifest entry")
    return LibraryProgramEntry(key, version, digest, path)


def program_manifest_entries(document: object) -> tuple[LibraryProgramEntry, ...]:
    if not isinstance(document, dict):
        raise ValueError("program manifest must be an object")
    raw_entries = cast("Mapping[str, object]", document).get("entries")
    if not isinstance(raw_entries, list):
        raise ValueError("program manifest entries must be a list")
    entries = cast("list[object]", raw_entries)
    result = tuple(_program_entry(raw) for raw in entries)
    if len({entry.key for entry in result}) != len(result):
        raise ValueError("duplicate program key")
    if len({entry.relative for entry in result}) != len(result):
        raise ValueError("duplicate program path")
    return result


def parse_program_manifest(raw: bytes) -> tuple[LibraryProgramEntry, ...]:
    """Parse raw ``programs_manifest.json`` UTF-8 bytes, raising ``ValueError`` on error.

    Manifest ``digest`` is the lowercase hex SHA-256 of the exact encoded program
    file bytes on disk. Callers on untrusted bundles should also enforce the
    manifest byte limit and safe JSON depth/duplicate-key limits.
    """
    try:
        document: object = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid program manifest JSON") from exc
    return program_manifest_entries(document)


def retarget_program_protocol(
    tree: Mapping[str, Any],
    *,
    from_protocol_id: str,
    to_protocol_id: str,
    to_version: str | None,
    to_file: str,
) -> dict[str, Any]:
    """Deep-copy ``tree`` and retarget only roles bound to ``from_protocol_id``.

    ``to_file`` must be a safe relative reference without ``..`` segments. When
    ``to_version`` is ``None`` the optional ``version`` key is removed.
    """
    import copy
    from pathlib import PurePosixPath, PureWindowsPath

    if (
        not to_file
        or to_file != to_file.strip()
        or "\\" in to_file
        or PurePosixPath(to_file).is_absolute()
        or bool(PureWindowsPath(to_file).drive)
        or ".." in to_file.split("/")
        or "" in to_file.split("/")
        or any(ord(ch) < 32 for ch in to_file)
    ):
        raise ValueError("to_file must be a safe relative path without '..'")
    result = copy.deepcopy(dict(tree))
    roles = cast("list[dict[str, Any]]", result.get("roles", ()))
    for role in roles:
        raw_protocol = role.get("protocol")
        if not isinstance(raw_protocol, dict):
            continue
        protocol = cast("dict[str, Any]", raw_protocol)
        if protocol.get("id") != from_protocol_id:
            continue
        protocol["id"] = to_protocol_id
        protocol["file"] = to_file
        if to_version is None:
            protocol.pop("version", None)
        else:
            protocol["version"] = to_version
    return result
