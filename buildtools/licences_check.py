"""The licences stage: every shipped package has a record (quality gates section 8).

Checks the record itself (loads, texts exist), the runtime dependency closure of the
installed ``protobench`` package and, when a build exists, every distribution and every
top-level Python package found in its ``_internal`` folder (in a macOS ``.app``: its
``Contents/Frameworks`` folder). A Linux release folder must have a
record for every file in it (the records' ``files`` patterns); Windows and macOS builds are
checked by distribution only until their file lists are known, and the stage says so.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable
from fnmatch import fnmatchcase
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parent.parent
RESOURCES = ROOT / "src" / "protobench" / "resources"
RELEASE_DIR = ROOT / "build" / "release"

sys.path.insert(0, str(ROOT / "src"))

from protobench.application.licences import Component, covered_packages, load_licences, normalise  # noqa: E402

#: Top-level entries of ``_internal`` that are not Python distributions: the interpreter's
#: own files (record "python") and PyInstaller's bootloader support (record
#: "pyinstaller-bootloader").
RUNTIME_ENTRIES = frozenset(
    {"base_library.zip", "lib-dynload", "python3.12", "pyi_rth", "pyinstaller"}
)


def find_builds(release_dir: Path) -> list[tuple[Path, Path]]:
    """``(release folder, folder of the program's files)`` of every build under ``release_dir``.

    That is ``_internal`` of a onedir build. A macOS ``.app`` has no ``_internal``: PyInstaller
    puts the code in ``Contents/Frameworks`` and the data in ``Contents/Resources`` and
    cross-links every top-level file and folder into the other one, so ``Contents/Frameworks``
    shows all of them (the dist-info folders as links)."""
    if not release_dir.is_dir():
        return []
    found = [(p.parent, p) for p in release_dir.glob("*/_internal")]
    found += [(p.parents[2], p) for p in release_dir.glob("*/*.app/Contents/Frameworks")]
    return sorted(found)


def runtime_closure(root: str = "protobench") -> set[str]:
    """Normalised names of ``root`` and every runtime dependency (markers evaluated)."""
    seen: set[str] = set()
    todo = [root]
    while todo:
        name = normalise(todo.pop())
        if name in seen:
            continue
        seen.add(name)
        try:
            requires = metadata.requires(name) or []
        except metadata.PackageNotFoundError:
            continue
        for text in requires:
            req = Requirement(text)
            if req.marker is None or req.marker.evaluate({"extra": ""}):
                todo.append(req.name)
    return seen


def built_distributions(internal: Path) -> set[str]:
    """Distributions whose metadata or top-level packages lie in a build's ``_internal``."""
    names = {normalise(p.name.split("-")[0]) for p in internal.glob("*.dist-info")}
    owners = metadata.packages_distributions()
    for entry in internal.iterdir():
        top = entry.name.split(".")[0]
        for dist in owners.get(top, []):
            names.add(normalise(dist))
    return names


def uncovered_files(folder: Path, components: Iterable[Component]) -> list[str]:
    """Files (and links) of a release folder that no record's ``files`` pattern matches."""
    patterns = [p for c in components for p in c.files]
    out: list[str] = []
    for path in sorted(folder.rglob("*")):
        if path.is_dir() and not path.is_symlink():
            continue
        rel = path.relative_to(folder).as_posix()
        if not any(fnmatchcase(rel, p) for p in patterns):
            out.append(rel)
    return out


def _extra_text_path(name: str) -> Path | None:
    """An extra text resolved inside the licence root, or ``None`` for a hostile path."""
    if "\\" in name or ":" in name:
        return None
    root = RESOURCES / "licences"
    try:
        path = (root / name).resolve()
        path.relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError):
        return None
    return path


def check(components: Iterable[Component], needed: set[str]) -> list[str]:
    """Problems: missing or unsafe texts and packages without a record."""
    comps = tuple(components)
    problems = [
        f"{c.id}: licence text {c.text} missing"
        for c in comps
        if not (RESOURCES / "licences" / c.text).is_file()
    ]
    referenced = {c.text for c in comps}
    for component in comps:
        for name in component.extra_texts:
            path = _extra_text_path(name)
            if path is None:
                problems.append(f"{component.id}: extra licence text {name} is unsafe")
                continue
            referenced.add(path.relative_to((RESOURCES / "licences").resolve()).as_posix())
            if not path.is_file():
                problems.append(f"{component.id}: extra licence text {name} missing")
        if "LGPL-3.0" in component.licence and "GPL-3.0.txt" not in component.extra_texts:
            problems.append(
                f"{component.id}: LGPL-3.0 component must declare extra text GPL-3.0.txt"
            )
    root = RESOURCES / "licences"
    problems.extend(
        f"licence text {path.relative_to(root).as_posix()} has no licences record"
        for path in sorted(root.rglob("*.txt"))
        if path.is_file() and path.relative_to(root).as_posix() not in referenced
    )
    covered = covered_packages(comps)
    problems.extend(f"package {name} has no licences record" for name in sorted(needed - covered))
    return problems


def main() -> int:
    """``python -m buildtools.licences_check``."""
    components = load_licences((RESOURCES / "licences.toml").read_bytes())
    needed = runtime_closure()
    builds = find_builds(RELEASE_DIR)
    for folder, internal in builds:
        found = built_distributions(internal)
        print(f"build {folder.name}: {len(found)} distributions")
        needed |= found
    problems = check(components, needed)
    for folder, _internal in builds:
        if "-linux-" in folder.name:
            missing = uncovered_files(folder, components)
            problems.extend(f"{folder.name}: no record for {m}" for m in missing)
            if not missing:
                print(f"build {folder.name}: every file has a record")
        else:
            print(
                f"build {folder.name}: per-file records skipped, they are kept for Linux "
                "builds only (checked by distribution)"
            )
    for line in problems:
        print(line)
    if problems:
        return 1
    print(f"licences: {len(components)} records cover {len(needed)} packages")
    return 0


if __name__ == "__main__":
    sys.exit(main())
