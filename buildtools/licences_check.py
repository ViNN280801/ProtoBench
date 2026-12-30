"""The licences stage: every shipped package has a record (quality gates section 8).

Checks the record itself (loads, texts exist), the runtime dependency closure of the
installed ``protobench`` package and, when a build exists, every distribution and every
top-level Python package found in its ``_internal`` folder (in a macOS ``.app``: its
``Contents/Frameworks`` folder). Linux and Windows release folders must have a record
for every file in them (the records' ``files`` patterns). macOS builds are checked by
distribution only. Windows Nuitka builds carry a separate report of the live payload.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterable
from contextlib import redirect_stdout
from fnmatch import fnmatchcase
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement

from buildtools import licence_collection
from buildtools.licence_sources import NoticeBook, notice_book
from buildtools.workspace import source_roots

ROOT = Path(__file__).resolve().parent.parent
RESOURCES = ROOT / "src" / "protobench" / "resources"
RELEASE_DIR = ROOT / "build" / "release"
LINUX_FOLDER = "protobench-*-pyinstaller-*-linux-*"

sys.path[:0] = [str(path) for path in source_roots(ROOT)]

from protobench.application.licences import (  # noqa: E402
    Component,
    LicencesError,
    covered_packages,
    load_licences,
    normalise,
    resolve_licence_text,
)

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


class FileRecords:
    """Resolve catalogue patterns while keeping Windows native and data files separate."""

    def __init__(self, components: Iterable[Component], *, windows: bool) -> None:
        self._windows = windows
        entries = tuple(components)
        self._versions = {c.id: c.version for c in entries}
        self._patterns = [
            (pattern.lower() if windows else pattern, component)
            for component in entries
            for pattern in component.files
            # Both interpreter builds use this path for their standard library.
            if pattern != "_internal/base_library.zip"
            or component.id == ("python-windows" if windows else "python")
        ]
        self._native = [(p, c) for p, c in self._patterns if p.endswith((".dll", ".pyd", ".exe"))]

    def version(self, component_id: str) -> str | None:
        return self._versions.get(component_id)

    def match(self, relative: str) -> set[Component]:
        name = relative.lower() if self._windows else relative
        binary = self._windows and name.endswith((".dll", ".pyd", ".exe"))
        patterns = self._native if binary else self._patterns
        return {component for pattern, component in patterns if fnmatchcase(name, pattern)}


def uncovered_files(folder: Path, components: Iterable[Component]) -> list[str]:
    """Files (and links) of a release folder that no record's ``files`` pattern matches."""
    records = FileRecords(components, windows="-windows-" in folder.name.lower())
    out: list[str] = []
    for path in sorted(folder.rglob("*")):
        if path.is_dir() and not path.is_symlink():
            continue
        rel = path.relative_to(folder).as_posix()
        if not records.match(rel):
            out.append(rel)
    return out


def check(components: Iterable[Component], needed: set[str]) -> list[str]:
    """Problems: missing or unsafe texts and packages without a record."""
    comps = tuple(components)
    problems: list[str] = []
    referenced: set[str] = set()
    root = RESOURCES / "licences"
    for component in comps:
        for extra, names in ((False, (component.text,)), (True, component.extra_texts)):
            label = "extra licence text" if extra else "licence text"
            for name in names:
                try:
                    path, relative = resolve_licence_text(root, name)
                except LicencesError:
                    problems.append(f"{component.id}: {label} {name} is unsafe")
                    continue
                referenced.add(relative)
                if not path.is_file():
                    problems.append(f"{component.id}: {label} {name} missing")
        if "LGPL-3.0" in component.licence and "GPL-3.0.txt" not in component.extra_texts:
            problems.append(
                f"{component.id}: LGPL-3.0 component must declare extra text GPL-3.0.txt"
            )
    problems.extend(
        f"licence text {path.relative_to(root).as_posix()} has no licences record"
        for path in sorted(root.rglob("*.txt"))
        if path.is_file() and path.relative_to(root).as_posix() not in referenced
    )
    covered = covered_packages(comps)
    problems.extend(f"package {name} has no licences record" for name in sorted(needed - covered))
    return problems


def _audit_onefiles(
    release_root: Path | None, components: tuple[Component, ...]
) -> tuple[int, list[str]]:
    """Count verified payloads, including builds found under the default directory."""
    from buildtools import windows_inventory

    root = release_root if release_root is not None else RELEASE_DIR.with_name("release-nuitka")
    if not root.exists() and release_root is None:
        return 0, []
    if not root.is_dir() or root.is_symlink() or root.is_junction():
        return 0, ["invalid Windows Nuitka release directory"]
    folders: set[Path] = set()
    archives: dict[Path, Path] = {}
    for path in root.iterdir():
        if not fnmatchcase(path.name.lower(), "protobench-*-nuitka-*-windows-*"):
            continue
        if path.name.endswith(windows_inventory.REPORT_SUFFIX):
            folders.add(path.with_name(path.name.removesuffix(windows_inventory.REPORT_SUFFIX)))
        elif path.suffix.lower() == ".zip":
            folder = path.with_suffix("")
            if folder in archives:
                return 0, ["multiple Windows ZIP archives for one build"]
            folders.add(folder)
            archives[folder] = path
        elif path.is_dir() or path.is_symlink() or path.is_junction():
            folders.add(path)
    if release_root is not None and not folders:
        return 0, ["no Windows Nuitka builds found in the specified release directory"]
    problems: list[str] = []
    for folder in sorted(folders):
        issues = windows_inventory.check(folder, components, archive=archives.get(folder))
        print(f"build {folder.name}: Windows inventory, {len(issues)} problems")
        problems.extend(f"{folder.name}: {issue}" for issue in issues)
    return len(folders) if not problems else 0, problems


def _folder_problems(folder: Path, components: tuple[Component, ...]) -> list[str]:
    issues = [f"no record for {path}" for path in uncovered_files(folder, components)]
    if "-windows-" in folder.name.lower():
        from buildtools import windows_inventory

        issues.extend(windows_inventory.check_pyinstaller(folder, components))
    return issues


def verify_windows_folder(folder: Path) -> None:
    """Gate a new Windows folder before launching it or creating the ZIP."""
    components = load_licences((RESOURCES / "licences.toml").read_bytes())
    problems = check(components, runtime_closure() | built_distributions(folder / "_internal"))
    problems.extend(_folder_problems(folder, components))
    if problems:
        raise RuntimeError("\n".join(problems))


def _pyinstaller_archives(root: Path, *, require_build: bool) -> list[str]:
    """Check ZIPs independently so removing a folder cannot hide an old archive."""
    from buildtools import windows_inventory

    if not root.is_dir():
        return []
    problems: list[str] = []
    for path in sorted(root.iterdir()):
        if require_build and fnmatchcase(path.name.lower(), LINUX_FOLDER):
            if path.is_dir() and not (path / "_internal").is_dir():
                problems.append(f"{path.name}: missing Linux PyInstaller payload")
        if not fnmatchcase(path.name.lower(), "protobench-*-pyinstaller-*-windows-*"):
            continue
        if path.suffix.lower() == ".zip":
            issues = windows_inventory.pyinstaller_zip_problems(path.with_suffix(""), path)
            problems.extend(f"{path.name}: {issue}" for issue in issues)
        elif path.is_dir() and not (path / "_internal").is_dir():
            problems.append(f"{path.name}: missing Windows PyInstaller payload")
    return problems


def _linux_export_problems(folder: Path) -> list[str]:
    """Require a populated onedir release with exactly the source notices."""
    from buildtools import windows_inventory

    internal = folder / "_internal"
    if any(path.is_symlink() or path.is_junction() for path in (folder, internal)):
        return ["unexpected link in Linux PyInstaller release"]
    problems: list[str] = []
    for path in (folder / "ProtoBench", internal / "base_library.zip"):
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            problems.append(f"missing or empty Linux PyInstaller file: {path.name}")
    problems.extend(windows_inventory.check_pyinstaller_notices(internal))
    return problems


def _audit(book: NoticeBook, release_root: Path | None, *, require_build: bool) -> bool:
    components = book.components
    needed = runtime_closure()
    builds = find_builds(RELEASE_DIR)
    for folder, internal in builds:
        found = built_distributions(internal)
        print(f"build {folder.name}: {len(found)} distributions")
        needed |= found
    problems = check(components, needed)
    checked = 0
    for folder, _internal in builds:
        name = folder.name.lower()
        if "-linux-" in name or "-windows-" in name:
            issues = _folder_problems(folder, components)
            linux = fnmatchcase(name, LINUX_FOLDER)
            if require_build and linux:
                issues.extend(_linux_export_problems(folder))
            problems.extend(f"{folder.name}: {issue}" for issue in issues)
            if not issues:
                print(f"build {folder.name}: every file has a record")
                if "-windows-" in name or linux:
                    checked += 1
        else:
            print(f"build {folder.name}: per-file records skipped (checked by distribution)")
    problems.extend(_pyinstaller_archives(RELEASE_DIR, require_build=require_build))
    onefiles, issues = _audit_onefiles(release_root, components)
    problems.extend(issues)
    if require_build and not (checked or onefiles):
        problems.append("no checked release available for export")
    for line in problems:
        print(line)
    if problems:
        return False
    print(f"licences: {len(components)} records cover {len(needed)} packages")
    return True


def main(
    release_root: Path | None = None, *, collect: Path | None = None, module: str | None = None
) -> int:
    """Audit the entire release before exporting any requested subset."""
    exporting = collect is not None or module is not None
    diagnostics = sys.stderr if module is not None and collect is None else sys.stdout
    with redirect_stdout(diagnostics):
        try:
            book = notice_book(ROOT)
            if not _audit(book, release_root, require_build=exporting):
                return 1
        except (LicencesError, OSError) as exc:
            print(f"licences: {exc}")
            return 1
    if exporting:
        try:
            licence_collection.report(book, collect, module)
        except (OSError, LicencesError) as exc:
            print(f"Cannot collect licence notices: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Check distribution and file licence records.",
        epilog="Export requires a checked release. For source notices without a build, "
        "run python -S -m buildtools.licence_collection.",
    )
    parser.add_argument(
        "--release-root", type=Path, help="Windows Nuitka output directory from deploy.py"
    )
    licence_collection.add_arguments(parser)
    args = parser.parse_args()
    sys.exit(main(args.release_root, collect=args.collect, module=args.module))
