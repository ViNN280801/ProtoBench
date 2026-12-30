"""Validate the offline notice catalogue against source manifests and the workspace lock."""

from __future__ import annotations

import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from buildtools.workspace import MEMBERS

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from protobench.application.licence_modules import (  # noqa: E402
    CONDITIONAL,
    DEPENDENCIES,
    EXTRAS,
    HID_MARKER,
    ModuleLicences,
    licence_modules,
)
from protobench.application.licences import (  # noqa: E402
    Component,
    LicencesError,
    load_licences,
    normalise,
    resolve_licence_text,
)

type Record = dict[str, Any]
_BUILD_TOOLS = {"nuitka": "nuitka-runtime", "pyinstaller": "pyinstaller-bootloader"}


@dataclass(frozen=True)
class NoticeBook:
    """Validated inputs for the exporter. Licence texts are copied without conversion."""

    version: str
    components: tuple[Component, ...]
    modules: tuple[ModuleLicences, ...]
    texts: dict[str, bytes]


def _texts(directory: Path, components: tuple[Component, ...]) -> dict[str, bytes]:
    texts: dict[str, bytes] = {}
    for c in components:
        if "LGPL-3.0" in c.licence and "GPL-3.0.txt" not in c.extra_texts:
            raise LicencesError(f"{c.id}: missing GPL-3.0.txt")
        for name in (c.text, *c.extra_texts):
            if name in texts:
                continue
            path, relative = resolve_licence_text(directory, name)
            if name != relative or name != path.name or not path.is_file():
                raise LicencesError(f"{c.id}: missing or unsafe text {name}")
            data = path.read_bytes()
            if not data.decode("utf-8").strip():
                raise LicencesError(f"{c.id}: empty text {name}")
            texts[name] = data
    if len({name.casefold() for name in texts}) != len(texts):
        raise LicencesError("ambiguous licence text filenames")
    unused = {p.relative_to(directory).as_posix() for p in directory.rglob("*.txt")} - texts.keys()
    if unused:
        raise LicencesError(f"unassigned licence texts {sorted(unused)}")
    return texts


def _edges(names: tuple[str, ...]) -> list[dict[str, str]]:
    """Expected uv.lock entries for base or optional runtime distributions."""
    return [
        {"name": name, "marker": HID_MARKER} if name == "hidapi" else {"name": name}
        for name in sorted(names)
    ]


def _distributions() -> set[str]:
    required = set(DEPENDENCIES)
    for deps in DEPENDENCIES.values():
        required.update(deps)
    for groups in (*EXTRAS.values(), *CONDITIONAL.values()):
        for names in groups.values():
            required.update(names)
    return required


def _check_lock(records: dict[str, Record], components: tuple[Component, ...]) -> None:
    by_id = {c.id: c for c in components}
    owners: dict[str, str] = {}
    for c in components:
        for package in c.packages:
            name = normalise(package)
            if name in owners:
                raise LicencesError(f"ambiguous owner for {name}")
            owners[name] = c.id
    for name, cid in _BUILD_TOOLS.items():
        if records[name]["version"] != by_id[cid].version:
            raise LicencesError(f"{name}: stale builder version")
    for name in sorted(_distributions()):
        row = records[name]
        owner = "pyside6" if name == "pyside6-essentials" else name
        if owners.get(name) != owner:
            raise LicencesError(f"{name}: wrong component")
        if name != "protobench" and row["version"] != by_id[owner].version:
            raise LicencesError(f"{name}: stale component version")
        base = DEPENDENCIES.get(name, ())
        conditional = tuple(n for deps in CONDITIONAL.get(name, {}).values() for n in deps)
        if row.get("dependencies", []) != _edges(base + conditional):
            raise LicencesError(f"{name}: locked runtime dependencies changed")
        if name.startswith("protobench-"):
            optional = {k: _edges(v) for k, v in EXTRAS.get(name, {}).items()}
            if row.get("optional-dependencies", {}) != optional:
                raise LicencesError(f"{name}: locked extras changed")


def _requirement(text: str, records: dict[str, Record], extra: str) -> dict[str, str]:
    """Match the workspace's pinned local and versioned external requirements to uv metadata."""
    spec, _, marker = text.partition(";")
    match = re.fullmatch(r"([\w.-]+)([<>=!~].+)", spec.strip())
    if not match:
        raise LicencesError(f"unsupported requirement {text}")
    name, version = normalise(match[1]), match[2]
    edge = {"name": name}
    if name.startswith("protobench-"):
        if version != "==" + records[name]["version"]:
            raise LicencesError(f"{name}: incompatible local version")
        edge["editable"] = "packages/" + name.removeprefix("protobench-")
    else:
        edge["specifier"] = version
    markers = [marker.strip().replace('"', "'")] if marker else []
    if extra:
        markers.append(f"extra == '{extra}'")
    if markers:
        edge["marker"] = " and ".join(markers)
    return edge


def _check_manifest(
    folder: Path, module: ModuleLicences, records: dict[str, Record], texts: dict[str, bytes]
) -> None:
    dist = module.component.id
    record = records[dist]
    project = tomllib.loads((folder / "pyproject.toml").read_text("utf-8"))["project"]
    expected = "." if module.id == "desktop" else f"packages/{module.id}"
    if (
        record["source"] != {"editable": expected}
        or project["name"] != dist
        or project["version"] != record["version"]
        or project["license"] != module.component.licence
        or project["license"] != "MIT"
    ):
        raise LicencesError(f"{dist}: inconsistent project metadata")
    notices = {"LICENSE": module.component.text}
    if module.id in ("frames", "storage"):
        notices["reveng-crc-catalogue.txt"] = "reveng-crc-catalogue.txt"
    if sorted(project["license-files"]) != sorted(notices):
        raise LicencesError(f"{dist}: incorrect licence files")
    for file, name in notices.items():
        if (folder / file).read_text("utf-8") != texts[name].decode("utf-8"):
            raise LicencesError(f"{dist}: changed {file}")
    groups = project.get("optional-dependencies", {})
    expected_groups = {"dev", "standalone"} if module.id == "desktop" else set(EXTRAS.get(dist, {}))
    if set(groups) != expected_groups:
        raise LicencesError(f"{dist}: optional dependencies changed")
    requirements = [_requirement(s, records, "") for s in project["dependencies"]]
    for extra, values in groups.items():
        requirements.extend(_requirement(s, records, extra) for s in values)
    metadata = record.get("metadata", {})
    if sorted(requirements, key=lambda row: row["name"]) != metadata.get("requires-dist", []):
        raise LicencesError(f"{dist}: stale dependency metadata")


def notice_book(root: Path = ROOT) -> NoticeBook:
    """Refuse a stale graph or incomplete notice set before creating any output."""
    resources = root / "src/protobench/resources"
    try:
        components = load_licences((resources / "licences.toml").read_bytes())
        modules = licence_modules(components)
        texts = _texts(resources / "licences", components)
        lock = tomllib.loads((root / "uv.lock").read_text("utf-8"))
        records = {row["name"]: row for row in lock["package"]}
        if len(records) != len(lock["package"]):
            raise LicencesError("ambiguous distribution records")
        workspace = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))["tool"]["uv"]
        if (
            workspace["workspace"]["members"] != list(MEMBERS)
            or sorted(f"packages/{m.id}" for m in modules[1:]) != sorted(MEMBERS)
            or lock["manifest"]["members"] != sorted(m.component.id for m in modules)
        ):
            raise LicencesError("workspace members changed")
        _check_lock(records, components)
        for module in modules:
            folder = root if module.id == "desktop" else root / "packages" / module.id
            _check_manifest(folder, module, records, texts)
        return NoticeBook(records["protobench"]["version"], components, modules, texts)
    except LicencesError:
        raise
    except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
        raise LicencesError(f"invalid licence sources: {exc}") from exc
