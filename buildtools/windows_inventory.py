"""Evidence for Windows PyInstaller folders and live Nuitka onefile extractions.

Each report belongs next to its release folder, outside the ZIP. The licence stage reads
evidence without executing a discovered binary. A digest detects accidental report damage.
It is not a signature or a substitute for inspecting a trusted build.
"""

from __future__ import annotations

import base64
import hashlib
import importlib
import json
import os
import platform
import re
import shutil
import stat
import sys
import tempfile
import zlib
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from importlib import metadata
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import cast
from zipfile import BadZipFile, ZipFile, ZipInfo

from buildtools import package
from buildtools.licences_check import FileRecords, runtime_closure
from protobench.application.licences import Component, load_licences, normalise

FORMAT = "protobench-windows-onefile-1"
NATIVE = (".exe", ".dll", ".pyd")
CATALOGUE = "protobench/resources/licences.toml"
REPORT_SUFFIX = ".windows-files.json"
ENTRY_DLL = "protobench_entry.dll"
_USB_SOURCE = "libusb_package/libusb-1.0.dll"
_USB_PATHS = {_USB_SOURCE, "libusb-1.0.dll"}
REDIST_FILES = {"msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll"}
# Check each copy separately. The wheel and interpreter releases ship different MSVC builds.
MSVC_VERSIONS = {
    "python": "14.34.31938.0",
    "numpy": "14.40.33810.0",
    "pyside6-essentials": "14.44.35211.0",
    "shiboken6": "14.44.35211.0",
    "msvc-redist": "14.51.36247.0",
}


def report_path(folder: Path) -> Path:
    return folder.with_name(folder.name + REPORT_SUFFIX)


def sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def file_version(path: Path) -> str | None:
    """Read the fixed PE file version as data. Some DLLs and PYDs have no resource."""
    reader = importlib.import_module("pefile")
    try:
        with reader.PE(str(path), fast_load=True) as image:
            resource = reader.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]
            image.parse_data_directories(directories=[resource])
            info = getattr(image, "VS_FIXEDFILEINFO", None)
            if not info:
                return None
            high, low = info[0].FileVersionMS, info[0].FileVersionLS
            return f"{high >> 16}.{high & 65535}.{low >> 16}.{low & 65535}"
    except reader.PEFormatError as exc:
        raise RuntimeError(f"invalid PE file: {path.name}") from exc


def _mode(path: Path) -> int:
    info = path.lstat()
    attributes = getattr(info, "st_file_attributes", 0)
    if stat.S_ISLNK(info.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise RuntimeError("unexpected link in Windows build")
    return info.st_mode


def _files(root: Path) -> Iterator[Path]:
    if not stat.S_ISDIR(_mode(root)):
        raise RuntimeError("invalid unpack directory")
    for path in root.iterdir():
        mode = _mode(path)
        if stat.S_ISDIR(mode):
            yield from _files(path)
        elif stat.S_ISREG(mode):
            yield path
        else:
            raise RuntimeError("unexpected special file in Windows build")


@dataclass(frozen=True, order=True)
class Source:
    """A local file with identical bytes. Paths are relative to the installation."""

    provider: str
    version: str
    path: str


def _wheel_sources(sizes: set[int], names: set[str]) -> Iterator[tuple[str, Source]]:
    for name in sorted(names):
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue
        root = Path(str(dist.locate_file(""))).resolve()
        for item in dist.files or ():
            if item.suffix.lower() not in NATIVE or item.size not in sizes:
                continue
            if item.is_absolute() or ".." in item.parts or PureWindowsPath(item).drive:
                continue
            path = Path(str(item.locate())).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                continue
            digest = sha256(path)
            recorded = item.hash
            encoded = base64.urlsafe_b64encode(bytes.fromhex(digest)).decode().rstrip("=")
            if recorded and recorded.mode == "sha256" and recorded.value == encoded:
                yield digest, Source(name, dist.version, item.as_posix())


def _redist_directories() -> Iterator[Path]:
    """Use the developer shell or a standard Visual Studio installation."""
    explicit = os.environ.get("VCToolsRedistDir")
    if explicit:
        yield Path(explicit)
        return
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        if root := os.environ.get(variable):
            yield from (Path(root) / "Microsoft Visual Studio").glob("*/*/VC/Redist/MSVC/14.*")


def _redist_sources(paths: set[str]) -> Iterator[tuple[str, Source]]:
    """Require the same bytes in a release CRT. A system directory alone is insufficient."""
    names = paths & REDIST_FILES
    if sys.platform != "win32" or not names:
        return
    directories = {root.resolve() for root in _redist_directories()}
    for directory in sorted(directories):
        for crt in (directory / "x64").glob("Microsoft.VC14?.CRT"):
            for name in sorted(names):
                path = crt / name
                if not path.is_file() or not path.resolve().is_relative_to(directory):
                    continue
                if version := file_version(path):
                    yield sha256(path), Source("msvc-redist", version, f"{crt.name}/{name}")


def source_index(sizes: set[int], payload: Iterable[str] = ()) -> dict[str, list[Source]]:
    """Index exact wheel matches, plus local interpreter files with no wheel RECORD."""
    paths = {p.lower() for p in payload}
    packages = runtime_closure()
    # Older onefiles included the optional NumPy type checker and its native dependencies.
    for name in ("mypy", "ast_serialize", "librt"):
        if any(path.startswith(name + "/") for path in paths):
            packages.add(normalise(name))
    matches: dict[str, list[Source]] = {}
    for digest, source in sorted(set(_redist_sources(paths))):
        matches.setdefault(digest, []).append(source)
    for digest, source in _wheel_sources(sizes, packages):
        matches.setdefault(digest, []).append(source)
    base = Path(sys.base_prefix)
    for directory in (base, base / "DLLs"):
        if not directory.is_dir():
            continue
        for path in directory.iterdir():
            if path.suffix.lower() not in NATIVE or not path.is_file():
                continue
            if path.stat().st_size in sizes and path.resolve().is_relative_to(base.resolve()):
                relative = path.relative_to(base).as_posix()
                source = Source("python", platform.python_version(), relative)
                matches.setdefault(sha256(path), []).append(source)
    return matches


def _source_path(source: Source) -> str:
    if source.provider == "python":
        return source.path.removeprefix("DLLs/")
    if source.provider == "msvc-redist":
        return PureWindowsPath(source.path).name
    return source.path


def _matches_destination(path: str, relative: str) -> bool:
    """Allow only the layout changes made by the Windows builders."""
    target = path.lower()
    source = relative.lower()
    if target == source or (source == _USB_SOURCE and target in _USB_PATHS):
        return True
    if source.startswith("pyside6/plugins/"):
        return target == source.replace("/plugins/", "/qt-plugins/", 1)
    if (
        source.startswith("pyside6/qt6")
        and source.endswith(".dll")
        or source in {"pyside6/pyside6.abi3.dll", "shiboken6/shiboken6.abi3.dll"}
    ):
        return target == source.split("/", 1)[1]
    suffix = ".cp312-win_amd64.pyd"
    return source.endswith(suffix) and target == source.removesuffix(suffix) + ".pyd"


def _matches_runtime(
    component: Component, source: Source, path: str, version: str | None, records: FileRecords
) -> bool:
    """A wheel or interpreter carrying another vendor's DLL has a separate version."""
    name = path.lower()
    if component.id == "protobench":
        return (
            path == ENTRY_DLL
            and source == Source("protobench", metadata.version("protobench"), ENTRY_DLL)
            and source.version == version
        )
    if component.id in {"python-windows", "libffi-windows", "system-openssl"}:
        extension = name.endswith(".pyd") or component.id != "python-windows"
        relative = ("DLLs/" if extension else "") + name
        return (
            source.provider == "python"
            and source.version == records.version("python-windows")
            and source.path.lower() == relative.lower()
        )
    if component.id == "qt6":
        return (
            source.provider == "pyside6-essentials"
            and source.version == component.version == records.version("pyside6")
        )
    if component.id == "numpy-openblas-windows":
        return source.provider == "numpy" and source.version == records.version("numpy")
    if component.id == "libusb":
        return (
            source.provider == "libusb-package"
            and source.version == records.version("libusb-package")
            and source.path.lower() == _USB_SOURCE
        )
    if component.id != "msvc-windows":
        return (
            source.provider in {normalise(p) for p in component.packages}
            and source.version == component.version
        )
    return _matches_msvc(component, source, name, version, records)


def _matches_msvc(
    component: Component, source: Source, name: str, version: str | None, records: FileRecords
) -> bool:
    if version != MSVC_VERSIONS.get(source.provider) or version not in component.version.split(
        ", "
    ):
        return False
    if name.startswith("msvcp"):
        return (
            source.provider == "msvc-redist"
            and source.version == version
            and re.fullmatch(r"Microsoft\.VC14[0-9]\.CRT/" + re.escape(name), source.path)
            is not None
        )
    if name.startswith("pyside6/"):
        provider, owner = "pyside6-essentials", "pyside6"
    elif name.startswith("shiboken6/"):
        provider, owner = "shiboken6", "shiboken6"
    elif name.startswith("numpy.libs/"):
        provider, owner = "numpy", "numpy"
    else:
        provider, owner = "python", "python-windows"
    return (
        source.provider == provider
        and source.version == records.version(owner)
        and source.path.lower() == name
    )


def _native_row(
    path: str,
    digest: str,
    version: str | None,
    matches: list[Source],
    records: FileRecords,
) -> dict[str, object]:
    """Keep file-pattern coverage independent from the evidence for the file's origin."""
    direct = records.match("_internal/" + path)
    owners = set(direct)
    problems: list[str] = []
    if not matches:
        problems.append("no verified source")
        if path.lower() in REDIST_FILES:
            problems.append("set VCToolsRedistDir to a matching Visual C++ Redistributable")
    for source in matches:
        relative = _source_path(source)
        recorded = records.match("_internal/" + relative)
        owners.update(recorded)
        if not recorded:
            problems.append("source has no record")
        if not _matches_destination(path, relative):
            problems.append("source path differs from destination")
        for component in recorded:
            if not _matches_runtime(component, source, path, version, records):
                problems.append(f"{component.id} source or version differs from catalogue")
    if not owners:
        problems.append("no record")
    if len(owners) > 1:
        problems.append("conflicting records")
    return {
        "path": path,
        "sha256": digest,
        "file_version": version,
        "sources": [asdict(s) for s in matches],
        "records": sorted(c.id for c in owners),
        "problems": sorted(set(problems)),
    }


def _source_notices() -> dict[str, str]:
    return {
        f"protobench/resources/{path.relative_to(package.RESOURCES).as_posix()}": sha256(path)
        for path in (package.RESOURCES / "licences").rglob("*.txt")
    }


def _folder_notices(files: dict[str, Path]) -> list[str]:
    problems: list[str] = []
    catalogue = files.get(CATALOGUE)
    if catalogue is None or sha256(catalogue) != sha256(package.RESOURCES / "licences.toml"):
        problems.append("missing or changed PyInstaller licence catalogue")
    expected = _source_notices()
    bundled = {
        name: sha256(file)
        for name, file in files.items()
        if name.startswith("protobench/resources/licences/") and name.endswith(".txt")
    }
    for name in sorted(expected.keys() | bundled.keys()):
        if expected.get(name) != bundled.get(name):
            problems.append(f"missing, changed or unexpected PyInstaller notice: {name}")
    return problems


def check_pyinstaller_notices(internal: Path) -> list[str]:
    """Check the bundled texts without walking platform-specific runtime links."""
    catalogue = internal / CATALOGUE
    try:
        for directory in (catalogue.parent.parent, catalogue.parent):
            if not stat.S_ISDIR(_mode(directory)):
                return ["invalid PyInstaller resource directory"]
        if not stat.S_ISREG(_mode(catalogue)):
            return ["invalid PyInstaller licence catalogue"]
        files = {CATALOGUE: catalogue}
        for path in _files(catalogue.parent / "licences"):
            files[path.relative_to(internal).as_posix()] = path
        return _folder_notices(files)
    except (OSError, RuntimeError):
        return ["missing or unsafe PyInstaller licence catalogue or notices"]


def _required_folder_files(folder: Path, files: dict[str, Path]) -> list[str]:
    required = {
        "base_library.zip",
        "python312.dll",
        "_ssl.pyd",
        "libcrypto-3.dll",
        "libssl-3.dll",
        "pyside6/plugins/platforms/qwindows.dll",
    }
    names = {name.lower() for name in files}
    missing = required - names
    if not _USB_PATHS.intersection(names):
        missing.add(_USB_SOURCE)
    exe = folder / "ProtoBench.exe"
    if not os.path.lexists(exe) or not stat.S_ISREG(_mode(exe)) or not exe.stat().st_size:
        missing.add(exe.name)
    return [f"missing Windows PyInstaller file: {name}" for name in sorted(missing)]


def check_pyinstaller(folder: Path, components: Iterable[Component]) -> list[str]:
    """Compare actual folder contents to installed sources, without running the program."""
    records = FileRecords(components, windows=True)
    internal = folder / "_internal"
    try:
        files = {p.relative_to(internal).as_posix(): p for p in _files(internal)}
        problems = _folder_notices(files)
        native = {n: p for n, p in files.items() if n.lower().endswith(NATIVE)}
        problems.extend(_required_folder_files(folder, files))
        builder = records.version("pyinstaller-bootloader")
        if not builder or f"-pyinstaller-{builder}-" not in folder.name.lower():
            problems.append("missing or mismatched PyInstaller bootloader record")
        sources = source_index({p.stat().st_size for p in native.values()}, native)
        for name, path in sorted(native.items()):
            digest = sha256(path)
            expected = _USB_SOURCE if name.lower() in _USB_PATHS else name.lower()
            matches = [s for s in sources.get(digest, ()) if _source_path(s).lower() == expected]
            version = file_version(path) if matches else None
            row = _native_row(name, digest, version, matches, records)
            issues = cast(list[str], row["problems"])
            if issues:
                problems.append(f"{name}: {', '.join(issues)}")
        return problems
    except (OSError, RuntimeError) as exc:
        return [f"invalid Windows PyInstaller payload: {exc}"]


class Snapshot:
    """Keep native files in private scratch until the short --check-start run has exited."""

    def __init__(self, scratch: Path) -> None:
        self._scratch = scratch
        self._native: dict[str, Path] = {}
        self._data: list[str] = []
        self._catalogue = ""
        self._notices: dict[str, str] = {}

    def capture(self, root: Path) -> None:
        """Inspect exactly one complete, live extraction. Refuse links and partial copies."""
        self._scratch.mkdir()
        paths = sorted(_files(root))
        for path in paths:
            if path.lstat().st_nlink > 1:
                raise RuntimeError("unexpected hard link in Windows payload")
            relative = path.relative_to(root).as_posix()
            if path.suffix.lower() in NATIVE:
                # Hard links keep the inspection fast. A different volume needs a copy.
                saved = self._scratch / f"{len(self._native)}{path.suffix}"
                try:
                    saved.hardlink_to(path)
                except OSError:
                    with saved.open("xb") as dest, path.open("rb") as source:
                        shutil.copyfileobj(source, dest)
                self._native[relative] = saved
            else:
                if relative == CATALOGUE:
                    self._catalogue = sha256(path)
                if relative.startswith("protobench/resources/licences/") and path.suffix == ".txt":
                    self._notices[relative] = sha256(path)
                if relative.startswith(package.LIBRARY_DEST + "/"):
                    # Do not export names of devices or library documents.
                    relative = package.LIBRARY_DEST + "/[private]"
                self._data.append(relative)
        if not self._catalogue or not self._native or sorted(_files(root)) != paths:
            raise RuntimeError("incomplete or changing Windows payload")

    def write(
        self, exe: Path, report: Path, builder_version: str, *, entry_sha256: str | None
    ) -> int:
        """Persist all gaps for the later mandatory check. Return the number of problems."""
        catalogue = package.RESOURCES / "licences.toml"
        if sha256(catalogue) != self._catalogue:
            raise RuntimeError("changed or missing Windows payload catalogue")
        components = load_licences(catalogue.read_bytes())
        records = FileRecords(components, windows=True)
        sources = source_index({p.stat().st_size for p in self._native.values()}, self._native)
        rows: list[dict[str, object]] = []
        for path, file in sorted(self._native.items()):
            digest = sha256(file)
            matches = sorted(sources.get(digest, ()))
            if path == ENTRY_DLL and digest == entry_sha256:
                matches.append(Source("protobench", metadata.version("protobench"), path))
            rows.append(_native_row(path, digest, file_version(file), matches, records))
        body: dict[str, object] = {
            "format": FORMAT,
            "builder_version": builder_version,
            "entry_sha256": entry_sha256,
            "executable_sha256": sha256(exe),
            "catalogue_sha256": self._catalogue,
            "notices": self._notices,
            "native": rows,
            "data": sorted(self._data),
        }
        problems = _problems(body, components)
        _write_report(report, body)
        return len(problems)


def _checksum(body: dict[str, object]) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def _read_report(path: Path) -> dict[str, object]:
    if not stat.S_ISREG(_mode(path)) or path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("invalid inventory report")
    raw = path.read_bytes()
    loaded: object = json.loads(raw)
    if not isinstance(loaded, dict):
        raise ValueError("invalid inventory report")
    body = cast(dict[str, object], loaded)
    if body.get("format") != FORMAT:
        raise ValueError("wrong inventory report format")
    if body.pop("checksum", None) != _checksum(body):
        raise ValueError("damaged inventory report")
    return body


def _write_report(path: Path, body: dict[str, object]) -> None:
    try:
        _read_report(path)
    except FileNotFoundError:
        pass
    except (ValueError, OSError, RecursionError) as exc:
        raise RuntimeError("refusing to replace an unrelated inventory report") from exc
    content = json.dumps({**body, "checksum": _checksum(body)}, indent=2, sort_keys=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / "inventory.json"
        staged.write_bytes((content + "\n").encode())
        os.replace(staged, path)


def _relative(value: object) -> str:
    if not isinstance(value, str) or not value or ":" in value or "\\" in value:
        raise ValueError("invalid inventory path")
    if any(part in ("", ".", "..") for part in value.split("/")):
        raise ValueError("invalid inventory path")
    return value


def _verify_row(row: dict[str, object], records: FileRecords) -> tuple[str, list[str]]:
    name = _relative(row["path"])
    digest = str(row["sha256"])
    if not name.lower().endswith(NATIVE) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("invalid native inventory entry")
    version = row["file_version"]
    if version is not None and not isinstance(version, str):
        raise ValueError("invalid PE version")
    matches = [
        Source(item["provider"], item["version"], _relative(item["path"]))
        for item in cast(list[dict[str, str]], row["sources"])
    ]
    expected = _native_row(name, digest, version, matches, records)
    if expected != row:
        raise ValueError("native inventory no longer matches the catalogue")
    return name, cast(list[str], expected["problems"])


def _problems(body: dict[str, object], components: Iterable[Component]) -> list[str]:
    problems: list[str] = []
    catalogue = {c.id: c for c in components}
    runtime = catalogue.get("nuitka-runtime")
    if runtime is None or runtime.version != body["builder_version"]:
        problems.append("missing or mismatched Nuitka runtime record")
    notices = _source_notices()
    if not notices or body["notices"] != notices:
        problems.append("onefile notices differ from the checked source texts")
    records = FileRecords(catalogue.values(), windows=True)
    if not isinstance(body["data"], list) or not isinstance(body["native"], list):
        raise ValueError("incomplete inventory")
    data = cast(list[str], body["data"])
    rows = cast(list[dict[str, object]], body["native"])
    if CATALOGUE not in data:
        raise ValueError("missing payload catalogue")
    for path in data:
        if _relative(path).lower().endswith(NATIVE) or not records.match("_internal/" + path):
            problems.append(f"no record for {path}")
    entry = [row for row in rows if row["path"] == ENTRY_DLL]
    if len(entry) != 1 or entry[0]["sha256"] != body.get("entry_sha256"):
        problems.append("missing or mismatched compiler digest for the Windows entry DLL")
    names: set[str] = set()
    for row in rows:
        name, issues = _verify_row(row, records)
        names.add(PureWindowsPath(name).name.lower())
        if issues:
            problems.append(f"{name}: {', '.join(issues)}")
    if not {"libusb-1.0.dll", "qwindows.dll"} <= names:
        problems.append("missing required Windows native files")
    return problems


def check_destination(folder: Path) -> None:
    """Never clear a directory with extra files or follow a redirect during a rebuild."""
    if not os.path.lexists(folder):
        return
    exe = folder / "ProtoBench.exe"
    if not stat.S_ISDIR(_mode(folder)) or list(folder.iterdir()) != [exe]:
        raise RuntimeError("unexpected files in Windows onefile destination")
    if not stat.S_ISREG(_mode(exe)):
        raise RuntimeError("invalid onefile executable")


def _zip_entry(entry: ZipInfo, name: str, kind: int) -> bool:
    """Accept the standard member type or unspecified Unix mode on Windows."""
    attributes = entry.external_attr
    return (
        entry.orig_filename == name
        and stat.S_IFMT(attributes >> 16) in (0, kind)
        and not attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        and not (kind == stat.S_IFREG and attributes & stat.FILE_ATTRIBUTE_DIRECTORY)
    )


def _member_digest(archive: ZipFile, entry: ZipInfo) -> str:
    with archive.open(entry) as member:
        actual = hashlib.sha256()
        while chunk := member.read(1024 * 1024):
            actual.update(chunk)
        return actual.hexdigest()


def _check_folder_member(entry: ZipInfo, file: Path, archive: ZipFile) -> bool:
    if not _zip_entry(entry, entry.filename, stat.S_IFREG):
        return False
    if entry.file_size != file.stat().st_size:
        return False
    return _member_digest(archive, entry) == sha256(file)


def pyinstaller_zip_problems(folder: Path, path: Path) -> list[str]:
    """Match the complete ZIP to the folder. Never extract or trust member paths."""
    try:
        if not stat.S_ISREG(_mode(path)) or path.stat().st_nlink != 1:
            return ["expected a regular Windows PyInstaller ZIP"]
        files = {p.relative_to(folder.parent).as_posix(): p for p in _files(folder)}
        directories = {
            parent.as_posix() + "/"
            for name in files
            for parent in PurePosixPath(name).parents
            if parent.parts
        }
        total = sum(p.stat().st_size for p in files.values())
        if not files or path.stat().st_size > total + max(1024 * 1024, total // 20):
            return ["invalid Windows PyInstaller ZIP size"]
        with ZipFile(path) as archive:
            for entry in archive.infolist():
                name = entry.filename
                if name in directories and _zip_entry(entry, name, stat.S_IFDIR):
                    if entry.file_size:
                        return ["nonempty Windows ZIP directory"]
                    directories.remove(name)
                elif name not in files or not _check_folder_member(entry, files.pop(name), archive):
                    return ["unexpected or changed Windows PyInstaller ZIP member"]
        return ["incomplete Windows PyInstaller ZIP"] if files else []
    except (BadZipFile, OSError, ValueError, RuntimeError, EOFError, zlib.error):
        return ["invalid Windows PyInstaller ZIP or missing release folder"]


def _zip_problems(path: Path, exe: Path, digest: str) -> list[str]:
    """Check an existing sibling ZIP, including one left behind by --no-package."""
    prefix = exe.parent.name + "/"
    try:
        if not stat.S_ISREG(_mode(path)) or path.lstat().st_nlink != 1:
            return ["expected a regular Windows ZIP"]
        with ZipFile(path) as archive:
            files: list[ZipInfo] = []
            directories = 0
            for entry in archive.infolist():
                if _zip_entry(entry, prefix + exe.name, stat.S_IFREG):
                    files.append(entry)
                elif _zip_entry(entry, prefix, stat.S_IFDIR) and entry.file_size == 0:
                    directories += 1
                else:
                    return ["unexpected member or link in Windows ZIP"]
            if len(files) != 1 or directories > 1:
                return ["expected one packaged executable in Windows ZIP"]
            if files[0].file_size != exe.stat().st_size:
                return ["Windows ZIP executable size differs from the release"]
            if _member_digest(archive, files[0]) != digest:
                return ["Windows ZIP executable differs from the checked release"]
    except (BadZipFile, OSError, ValueError, RuntimeError, EOFError, zlib.error):
        return ["invalid Windows ZIP"]
    return []


def check(
    folder: Path, components: Iterable[Component], *, archive: Path | None = None
) -> list[str]:
    """Check the folder and its evidence together, without executing the program."""
    exe = folder / "ProtoBench.exe"
    try:
        check_destination(folder)
        body = _read_report(report_path(folder))
        digest = sha256(exe)
        if body["executable_sha256"] != digest:
            return ["stale inventory for a different executable"]
        if body["catalogue_sha256"] != sha256(package.RESOURCES / "licences.toml"):
            return ["changed licence catalogue since inspection"]
        problems = _problems(body, components)
        if archive is None:
            archive = folder.with_name(folder.name + ".zip")
        if os.path.lexists(archive):
            problems.extend(_zip_problems(archive, exe, digest))
        return problems
    except (ValueError, OSError, KeyError, AttributeError, TypeError, RuntimeError):
        return ["missing or invalid Windows inventory report, rebuild with deploy.py"]
