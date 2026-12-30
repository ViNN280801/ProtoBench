"""Compatibility of the archived and current dependency graphs for paired timings.

Within one layout all manifests and the lock must match after CRLF normalization. For an archive
predating the library split, model just the two new local distributions and their
tool paths. Everything else, including dev requirements, markers, sources, hashes,
build requirements and all lock metadata, must survive the comparison.
"""

from __future__ import annotations

import hashlib
import json
import tomllib
from pathlib import Path
from typing import Any

from buildtools.workspace import MEMBERS, MODULES, source_roots

# Each pair pins both full manifest sets. Later dependency or tooling changes
# cannot reuse an exception for a local package split.
_WITH_TRANSPORTS = "6425f0eb59842454b115774923efd8c9960620af5903b95d95d6e5f41756b2d7"
TRANSITIONS = {
    (2, 3): (
        "0f3a00b74485576840655392d108edfd7fae114b9a0af426d8ea7c14ef7d490b",
        _WITH_TRANSPORTS,
    ),
    (3, 4): (
        _WITH_TRANSPORTS,
        "640055955d6c61861ea35eddef378b32071945e55eead249fcd37e5e6a8ddd5c",
    ),
}
_LIBRARIES = [f"{member}/pyproject.toml" for member in MEMBERS]

# The original transition predates transports.
_ORIGINAL_MEMBERS = MEMBERS[:2]
_NAMES = ("protobench-core", "protobench-frames")
_IMPORTS = ("protobench_core", "protobench_frames")
_VERSION = "0.1.0.0.dev0"
_PINS = [f"{name}=={_VERSION}" for name in _NAMES]
_SOURCES = [f"{member}/src" for member in _ORIGINAL_MEMBERS]


def _extend_tools(tools: dict[str, Any]) -> None:
    """Apply only the extra source locations required by the two packages."""
    checked = [*_SOURCES, "packages/examples", "packages/tests"]
    if "mypy" in tools:
        mypy = tools["mypy"]
        mypy["mypy_path"] = [*mypy["mypy_path"].split(":"), *_SOURCES]
        mypy["files"].extend(checked)
    if "pyright" in tools:
        pyright = tools["pyright"]
        pyright["include"].extend(checked)
        pyright.setdefault("extraPaths", []).extend(["src", *_SOURCES])
        for env in pyright["executionEnvironments"]:
            env.setdefault("extraPaths", []).extend(_SOURCES)
    if "pytest" in tools:
        tools["pytest"]["ini_options"]["pythonpath"].extend(["src", *_SOURCES, "."])
    if "coverage" in tools:
        tools["coverage"]["run"]["source"].extend(_IMPORTS)
    if "importlinter" in tools:
        linter = tools["importlinter"]
        linter["root_packages"].extend(_IMPORTS)
        layers, forbidden = linter["contracts"]
        layers["layers"].extend(reversed(_IMPORTS))
        forbidden["source_modules"].extend(reversed(_IMPORTS))
    if "mutmut" in tools:
        mutation = tools["mutmut"]
        roots = [f"{src}/{name}/" for src, name in zip(_SOURCES, _IMPORTS, strict=True)]
        mutation["source_paths"].extend(roots)
        for folder in ("checksums", "frame", "expr", "receive"):
            mutation["only_mutate"].remove(f"src/protobench/domain/{folder}/*")
        mutation["only_mutate"][:0] = [f"{root}*" for root in roots]
        copies = mutation["also_copy"]
        copies.insert(copies.index("README.md"), "LICENSE")
        metadata = [
            f"{member}/{file}"
            for member in _ORIGINAL_MEMBERS
            for file in ("pyproject.toml", "LICENSE", "README.md")
        ]
        copies[:0] = [
            *metadata,
            "packages/frames/reveng-crc-catalogue.txt",
            "packages/tests/",
            "packages/examples/",
        ]


def _metadata_matches(doc: dict[str, Any], python: str, index: int) -> bool:
    project = doc["project"]
    return (
        doc.keys() <= {"project", "build-system", "tool"}
        and doc["build-system"]
        == {
            "build-backend": "setuptools.build_meta",
            "requires": ["setuptools>=77"],
        }
        and doc.get("tool", {}).keys() <= {"setuptools"}
        and project.keys()
        <= {
            "name",
            "version",
            "description",
            "readme",
            "license",
            "license-files",
            "authors",
            "requires-python",
            "dependencies",
        }
        and project["name"] == _NAMES[index]
        and project["version"] == _VERSION
        and project["requires-python"] == python
        and project["dependencies"] == _PINS[:index]
    )


def _remove_local_edges(lock: dict[str, Any]) -> None:
    """Recognize the exact new lock records, rejecting any additional dependency."""
    if lock.pop("manifest") != {"members": ["protobench", *_NAMES]}:
        raise ValueError("unexpected workspace members")
    packages: list[dict[str, Any]] = lock["package"]
    (app,) = (pkg for pkg in packages if pkg["name"] == "protobench")
    entries = [{"name": name} for name in _NAMES]
    sources = [{"editable": path} for path in _ORIGINAL_MEMBERS]
    requires = [{**e, **s} for e, s in zip(entries, sources, strict=True)]
    for i, entry in enumerate(entries):
        app["dependencies"].remove(entry)
        app["metadata"]["requires-dist"].remove(requires[i])
        record: dict[str, Any] = {**entry, "version": _VERSION, "source": sources[i]}
        if i:
            record["dependencies"] = entries[:i]
            record["metadata"] = {"requires-dist": requires[:i]}
        packages.remove(record)


def _same(expected: object, actual: object) -> bool:
    # JSON also distinguishes TOML booleans from integers, unlike Python equality.
    return json.dumps(expected, sort_keys=True, allow_nan=False) == json.dumps(
        actual, sort_keys=True, allow_nan=False
    )


def _read(path: Path) -> bytes:
    """Ignore only the CRLF conversion that Git can apply to an archive or checkout."""
    return path.read_bytes().replace(b"\r\n", b"\n")


def _transition(base: Path, root: Path) -> bool:
    def read(tree: Path, name: str) -> dict[str, Any]:
        return tomllib.loads(_read(tree / name).decode("utf-8"))

    project = read(base, "pyproject.toml")
    python = project["project"]["requires-python"]
    for i, name in enumerate(_LIBRARIES[:2]):
        if not _metadata_matches(read(root, name), python, i):
            return False
    project["project"]["dependencies"][:0] = _PINS
    tools = project["tool"]
    uv = tools["uv"]
    if "workspace" in uv or "sources" in uv:
        return False
    uv["workspace"] = {"members": list(_ORIGINAL_MEMBERS)}
    uv["sources"] = {name: {"workspace": True} for name in _NAMES}
    _extend_tools(tools)
    if not _same(project, read(root, "pyproject.toml")):
        return False
    lock = read(root, "uv.lock")
    _remove_local_edges(lock)
    return _same(read(base, "uv.lock"), lock)


def manifest_digest(root: Path, members: int) -> str:
    """Hash length-prefixed files in application, lock and workspace order."""
    digest = hashlib.sha256()
    for name in ("pyproject.toml", "uv.lock", *_LIBRARIES[:members]):
        data = _read(root / name)
        digest.update(len(data).to_bytes(8))
        digest.update(data)
    return digest.hexdigest()


def revision_sources(root: Path) -> tuple[Path, ...]:
    """A complete monolith or workspace, never a mix with installed packages."""
    # Each split appended a library. Core and frames arrived together.
    count = sum((root / member).exists() for member in MEMBERS)
    if count == 1:
        return ()
    sources = source_roots(root)[: count + 1]
    for path, name in zip(sources, ("protobench", *MODULES), strict=False):
        init = path / name / "__init__.py"
        if not init.is_file() or not init.resolve().is_relative_to(root.resolve()):
            return ()
    return sources


def compatible(base: Path, root: Path) -> bool:
    """Accept identical installations or one known local package split."""
    archived, current = revision_sources(base), revision_sources(root)
    if not archived or not current:
        return False
    counts = len(archived) - 1, len(current) - 1
    if counts in TRANSITIONS:
        pair = manifest_digest(base, counts[0]), manifest_digest(root, counts[1])
        return pair == TRANSITIONS[counts]
    if counts == (0, 2):
        try:
            return _transition(base, root)
        except (KeyError, ValueError, TypeError, AttributeError, IndexError):
            return False
    if len(archived) != len(current):
        return False
    paths = ["pyproject.toml", "uv.lock", *_LIBRARIES[: counts[0]]]
    return all(_read(base / path) == _read(root / path) for path in paths)
