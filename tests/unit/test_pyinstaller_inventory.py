"""Desktop metadata, native dependencies and licence texts in PyInstaller folders."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest

from buildtools import licences_check, package, windows_inventory as inventory
from protobench.application.licences import load_licences

pytestmark = pytest.mark.unit
FOLDER = "ProtoBench-0.1.0.0-pyinstaller-6.22.3-python3.12-windows-x86_64"
QT_RUNTIME = "PySide6/MSVCP140.dll"
BINDING_RUNTIME = "shiboken6/VCRUNTIME140_1.dll"
TLS = "libssl-3.dll"
USB = "libusb_package/libusb-1.0.dll"
PLUGIN = "PySide6/plugins/platforms/qwindows.dll"
NOTICES = "protobench/resources/licences"


@pytest.mark.parametrize("platform", ["win32", "linux"])
@pytest.mark.parametrize("extra", [None, "unknown.txt", "nested/file.txt", "SOURCES.txt/item"])
def test_editable_ui_metadata_is_omitted_only_for_the_exact_desktop_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, extra: str | None
) -> None:
    work = tmp_path / "work"
    source = work / "dist" / package.NAME / "_internal"
    ui = "protobench_ui.egg-info"
    files = {"PKG-INFO", "SOURCES.txt", "dependency_links.txt", "requires.txt", "top_level.txt"}
    if extra:
        files.discard(extra.split("/")[0])
        files.add(extra)
    keep = {
        "protobench.egg-info/PKG-INFO",
        "protobench_ui-0.1.0.0.dev0.dist-info/METADATA",
        "other.egg-info/PKG-INFO",
        f"vendor/{ui}/PKG-INFO",
    }
    for name in keep | {f"{ui}/{file}" for file in files}:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name, encoding="utf-8")

    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(package, "generated_entry", lambda: "")
    monkeypatch.setattr(package, "prune_linux", lambda folder: [])
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: None)
    system = "windows" if platform == "win32" else "linux"
    target = package.Target("1.2.3.4", "6.22.3", "3.12", system, "x86_64")
    folder = package.pyinstaller(target, work_root=work, release_root=tmp_path / "release")

    internal = folder / "_internal"
    assert all((source / ui / file).is_file() for file in files)
    assert all((internal / name).read_text("utf-8") == name for name in keep)
    if extra is None:
        assert not (internal / ui).exists()
    else:
        records = load_licences((package.RESOURCES / "licences.toml").read_bytes())
        assert f"_internal/{ui}/{extra}" in licences_check.uncovered_files(folder, records)


def test_windows_copy_leaves_host_files_out_of_the_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    source = work / "dist" / package.NAME / "_internal"
    omit = {
        "api-ms-win-core-file-l2-1-0.dll",
        "API-MS-Win-CRT-Time-L1-1-0.DLL",
        "api-ms-win-crt-private-l1-1-0.dll",
        "ucrtbase.dll",
        "PySide6/opengl32sw.dll",
        "PySide6/plugins/imageformats/qpdf.dll",
        "libcrypto-3-x64.dll",
        "libssl-3-x64.dll",
    }
    keep = {
        "vendor/ucrtbase.dll",
        "api-ms-win-unknown-l1-1-0.dll",
        "api-ms-win-crt-private-l1-2-0.dll",
        "vendor/api-ms-win-crt-private-l1-1-0.dll",
        "PySide6/Qt6OpenGL.dll",
        "PySide6/plugins/platforms/qwindows.dll",
        "PySide6/plugins/tls/qschannelbackend.dll",
        "libcrypto-3.dll",
        "libffi-8.dll",
        TLS,
        QT_RUNTIME,
        BINDING_RUNTIME,
    }
    for name in omit | keep:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"dll")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(package, "generated_entry", lambda: "")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: None)
    target = package.Target("1.2.3.4", "6.22.3", "3.12", "windows", "x86_64")

    folder = package.pyinstaller(target, work_root=work, release_root=tmp_path / "release")
    assert all((source / name).is_file() for name in omit | keep)
    assert all((folder / "_internal" / name).is_file() for name in keep)
    assert not any((folder / "_internal" / name).exists() for name in omit)


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "release"
    folder = root / FOLDER
    internal = folder / "_internal"
    shutil.copytree(package.RESOURCES / "licences", internal / NOTICES)
    shutil.copyfile(package.RESOURCES / "licences.toml", internal / inventory.CATALOGUE)
    (folder / "ProtoBench.exe").write_bytes(b"bootloader")
    (internal / "base_library.zip").write_bytes(b"stdlib")
    sources: dict[str, list[inventory.Source]] = {}
    for name, provider, version, relative in (
        (QT_RUNTIME, "pyside6-essentials", "6.9.3", QT_RUNTIME.lower()),
        (BINDING_RUNTIME, "shiboken6", "6.9.3", BINDING_RUNTIME.lower()),
        (TLS, "python", "3.12.0", "DLLs/" + TLS),
        ("libcrypto-3.dll", "python", "3.12.0", "DLLs/libcrypto-3.dll"),
        ("_ssl.pyd", "python", "3.12.0", "DLLs/_ssl.pyd"),
        ("python312.dll", "python", "3.12.0", "python312.dll"),
        (USB, "libusb-package", "1.0.30.1", USB),
        (PLUGIN, "pyside6-essentials", "6.9.3", PLUGIN),
    ):
        path = internal / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
        sources[inventory.sha256(path)] = [inventory.Source(provider, version, relative)]
    monkeypatch.setattr(inventory, "source_index", lambda *args: sources)
    monkeypatch.setattr(inventory, "file_version", lambda path: "14.44.35211.0")
    monkeypatch.setattr(licences_check, "RELEASE_DIR", root)
    monkeypatch.setattr(licences_check, "built_distributions", lambda _: set())
    return folder


def test_wheel_and_interpreter_files_need_their_bundled_notices(folder: Path) -> None:
    assert licences_check.main() == 0
    text = (folder / "_internal" / NOTICES / "microsoft-runtime.txt").read_text("utf-8")
    assert "PySide6" in text and "Shiboken" in text


@pytest.mark.parametrize(
    ("relative", "message"),
    [
        (inventory.CATALOGUE, "catalogue"),
        (NOTICES + "/microsoft-runtime.txt", "microsoft-runtime.txt"),
        (NOTICES + "/libffi-windows.txt", "libffi-windows.txt"),
        (NOTICES + "/extra.txt", "extra.txt"),
        (QT_RUNTIME, "no verified source"),
        (BINDING_RUNTIME, "no verified source"),
        (TLS, "no verified source"),
    ],
)
def test_stale_or_missing_evidence_is_reported_without_modifying_the_folder(
    folder: Path, relative: str, message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = folder / "_internal" / relative
    remove = relative.endswith("libffi-windows.txt")
    if remove:
        path.unlink()
    else:
        path.write_bytes(b"changed")

    assert licences_check.main() == 1
    assert message in capsys.readouterr().out
    assert not path.exists() if remove else path.read_bytes() == b"changed"


def test_runtime_from_another_wheel_cannot_replace_a_known_copy(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = folder / "_internal" / QT_RUNTIME
    impostor = inventory.Source("shiboken6", "6.9.3", QT_RUNTIME)
    sources = {inventory.sha256(name): [impostor]}
    monkeypatch.setattr(inventory, "source_index", lambda *args: sources)
    records = load_licences((package.RESOURCES / "licences.toml").read_bytes())
    issues = inventory.check_pyinstaller(folder, records)
    assert any(QT_RUNTIME in issue and "source or version" in issue for issue in issues)


@pytest.mark.parametrize("name", ["libusb_package/libusb-1.0.dll", "libusb-1.0.dll"])
@pytest.mark.parametrize("damage", ["", "version", "provider", "path", "payload"])
def test_libusb_uses_only_the_verified_package_binary(
    folder: Path, monkeypatch: pytest.MonkeyPatch, name: str, damage: str
) -> None:
    (folder / "_internal" / USB).unlink()
    path = folder / "_internal" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"usb")
    source = inventory.Source(
        "other" if damage == "provider" else "libusb-package",
        "1.0.30.2" if damage == "version" else "1.0.30.1",
        "libusb-1.0.dll" if damage == "path" else "libusb_package/libusb-1.0.dll",
    )
    sources = inventory.source_index(set())
    sources[inventory.sha256(path)] = [source]
    monkeypatch.setattr(inventory, "source_index", lambda *args: sources)
    if damage == "payload":
        path.write_bytes(b"changed")
    records = load_licences((package.RESOURCES / "licences.toml").read_bytes())

    issues = inventory.check_pyinstaller(folder, records)
    if damage:
        assert any(name in issue for issue in issues)
    else:
        assert issues == []


@pytest.mark.parametrize(
    "origin",
    [
        inventory.Source("python", "3.12.1", "DLLs/" + TLS),
        inventory.Source("python", "3.12.0", TLS),
        inventory.Source("some-wheel", "3.12.0", TLS),
    ],
)
def test_ssl_must_come_from_the_installed_interpreter(
    folder: Path, monkeypatch: pytest.MonkeyPatch, origin: inventory.Source
) -> None:
    sources = inventory.source_index(set())
    sources[inventory.sha256(folder / "_internal" / TLS)] = [origin]
    monkeypatch.setattr(inventory, "source_index", lambda *args: sources)
    records = load_licences((package.RESOURCES / "licences.toml").read_bytes())

    assert any(TLS in issue for issue in inventory.check_pyinstaller(folder, records))


def test_shared_bytecode_path_is_owned_by_the_target_interpreter() -> None:
    records = load_licences((package.RESOURCES / "licences.toml").read_bytes())
    for windows, owner in [(True, "python-windows"), (False, "python")]:
        match = licences_check.FileRecords(records, windows=windows).match
        assert {row.id for row in match("_internal/base_library.zip")} == {owner}


@pytest.mark.parametrize(
    "name",
    [
        "ProtoBench.exe",
        "_internal/base_library.zip",
        "_internal/python312.dll",
        "_internal/_ssl.pyd",
        "_internal/" + TLS,
        "_internal/libcrypto-3.dll",
        "_internal/" + USB,
        "_internal/" + PLUGIN,
    ],
)
def test_archive_audit_requires_key_files(folder: Path, name: str) -> None:
    (folder / name).unlink()
    assert licences_check.main() == 1


@pytest.mark.parametrize("damage", ["", "missing", "extra", "stale", "wrong-root", "no-folder"])
def test_windows_folder_zip_must_match_the_release(folder: Path, damage: str) -> None:
    archive = folder.with_name(folder.name + ".zip")
    with ZipFile(archive, "w") as package_zip:
        for file in folder.rglob("*"):
            name = file.relative_to(folder.parent).as_posix()
            if damage == "missing" and file.name == TLS:
                continue
            if damage == "wrong-root":
                name = "other/" + name
            if damage == "stale" and file.name == TLS:
                package_zip.writestr(name, b"x" * file.stat().st_size)
            else:
                package_zip.write(file, name)
        if damage == "extra":
            package_zip.writestr(folder.name + "/unlisted.dll", b"unexpected")
    if damage == "no-folder":
        shutil.rmtree(folder)
    before = inventory.sha256(archive)

    assert licences_check.main() == int(bool(damage))
    assert inventory.sha256(archive) == before


def test_windows_folder_audit_requires_internal_folder(folder: Path) -> None:
    shutil.rmtree(folder / "_internal")
    assert licences_check.main() == 1


def test_check_build_blocks_changed_dependency_before_launch(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(package, "check_lazy_modules", lambda _: [])
    monkeypatch.setattr(package, "check_windows_version", lambda _: None)
    (folder / "_internal" / TLS).write_bytes(b"unknown")

    with pytest.raises(RuntimeError, match="libssl-3.dll"):
        package.check_build(folder)
