"""File evidence from a live Windows onefile extraction and its separate licence gate."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import pytest
from support import needs_symlinks

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from buildtools import licences_check, nuitka_build, package  # noqa: E402
from buildtools import windows_inventory as inventory  # noqa: E402
from protobench.application.licences import load_licences  # noqa: E402

pytestmark = pytest.mark.unit

FOLDER = "ProtoBench-0.1.0.0-nuitka-4.3.5-python3.12-windows-x86_64"
PLUGIN = "PySide6/qt-plugins/platforms/qwindows.dll"
USB = "libusb-1.0.dll"
ENTRY = "protobench_entry.dll"
VERSION = "0.1.0.0"
ENTRY_DIGEST = hashlib.sha256(b"generated").hexdigest()


def _payload(root: Path) -> Path:
    files = {
        PLUGIN: b"plugin",
        USB: b"usb",
        ENTRY: b"generated",
        "protobench/resources/licences.toml": (package.RESOURCES / "licences.toml").read_bytes(),
        "protobench/resources/library/private.json": b"confidential",
    }
    for name, content in files.items():
        dest = root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
    shutil.copytree(package.RESOURCES / "licences", root / "protobench" / "resources" / "licences")
    return root


def _sources() -> dict[str, list[inventory.Source]]:
    return {
        hashlib.sha256(b"plugin").hexdigest(): [
            inventory.Source(
                "pyside6-essentials", "6.9.3", "PySide6/plugins/platforms/qwindows.dll"
            )
        ],
        hashlib.sha256(b"usb").hexdigest(): [
            inventory.Source("libusb-package", "1.0.30.1", "libusb_package/libusb-1.0.dll")
        ],
    }


@pytest.fixture
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        inventory,
        "file_version",
        lambda path: VERSION if path.read_bytes() == b"generated" else "1.2.3.4",
    )
    monkeypatch.setattr(inventory, "source_index", lambda *_a: _sources())
    monkeypatch.setattr(licences_check, "RELEASE_DIR", tmp_path / "release")
    return tmp_path / "release-nuitka"


def _build(folder: Path, payload: Path, work: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    exe = folder / "ProtoBench.exe"
    exe.write_bytes(b"compiled")
    snapshot = inventory.Snapshot(work)
    snapshot.capture(payload)
    report = inventory.report_path(folder)
    snapshot.write(exe, report, "4.3.5", entry_sha256=ENTRY_DIGEST)
    return report


@pytest.mark.parametrize("suffix", ["", "-extended"])
def test_unpacked_files_verified_by_digest_after_relocation(
    isolated: Path, tmp_path: Path, suffix: str
) -> None:
    root = _payload(tmp_path / "unpacked")
    folder = isolated / (FOLDER + suffix)
    report = _build(folder, root, tmp_path / "check")
    assert list(folder.iterdir()) == [folder / "ProtoBench.exe"]
    assert report.parent == isolated
    raw = report.read_bytes()
    assert b"private.json" not in raw and b"confidential" not in raw
    assert str(tmp_path).encode() not in raw
    doc = json.loads(raw)
    assert doc["executable_sha256"] == hashlib.sha256(b"compiled").hexdigest()
    rows = {row["path"]: row for row in doc["native"]}
    assert set(rows) == {PLUGIN, USB, ENTRY}
    assert rows[PLUGIN]["file_version"] == "1.2.3.4"
    assert rows[PLUGIN]["sha256"] == hashlib.sha256(b"plugin").hexdigest()
    assert rows[PLUGIN]["sources"][0]["path"] == "PySide6/plugins/platforms/qwindows.dll"
    assert rows[PLUGIN]["records"] == ["qt6"]
    assert rows[USB]["records"] == ["libusb"]
    assert licences_check.main() == 0
    copied = _payload(tmp_path / "fresh")
    assert _build(folder, copied, tmp_path / "again").read_bytes() == raw


def test_diagnostic_keeps_unknown_files_and_gate_reports_them(
    isolated: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _payload(tmp_path / "unpacked")
    for rel in ("numpy.libs/MSVCP140.DLL", "numpy/foreign.pyd", "extra.exe", "extra.txt"):
        path = root / rel
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"unknown")
    (root / USB).write_bytes(b"other bytes with a familiar name")
    report = _build(isolated / FOLDER, root, tmp_path / "capture")
    doc = json.loads(report.read_bytes())
    rows = {row["path"]: row for row in doc["native"]}
    assert not rows["numpy.libs/MSVCP140.DLL"]["records"]
    assert not rows["numpy/foreign.pyd"]["records"]
    assert not rows[USB]["sources"]
    assert licences_check.main() == 1
    out = capsys.readouterr().out
    for rel in ("numpy.libs/MSVCP140.DLL", "numpy/foreign.pyd", "extra.exe", "extra.txt", USB):
        assert rel in out


@pytest.mark.parametrize("damage", ["missing", "truncated", "dropped", "exe", "extra"])
def test_gate_refuses_stale_or_partial_evidence(
    isolated: Path, tmp_path: Path, damage: str
) -> None:
    folder = isolated / FOLDER
    report = _build(folder, _payload(tmp_path / "unpacked"), tmp_path / "capture")
    if damage == "missing":
        report.unlink()
    elif damage == "truncated":
        report.write_bytes(b"{")
    elif damage == "dropped":
        doc = json.loads(report.read_bytes())
        doc["native"].pop()
        report.write_text(json.dumps(doc), encoding="utf-8")
    elif damage == "exe":
        (folder / "ProtoBench.exe").write_bytes(b"changed")
    else:
        (folder / "extra.dll").touch()
    assert licences_check.main() == 1


@needs_symlinks
def test_capture_refuses_a_link_to_another_tree(tmp_path: Path) -> None:
    root = _payload(tmp_path / "unpacked")
    outside = tmp_path / "foreign"
    outside.mkdir()
    (outside / "unexpected.dll").touch()
    (root / "external").symlink_to(outside, target_is_directory=True)
    with pytest.raises(RuntimeError, match="link"):
        inventory.Snapshot(tmp_path / "capture").capture(root)


def test_report_does_not_overwrite_unrelated_files(isolated: Path, tmp_path: Path) -> None:
    isolated.mkdir()
    report = inventory.report_path(isolated / FOLDER)
    report.write_bytes(b"do not overwrite")
    with pytest.raises(RuntimeError, match="report"):
        _build(isolated / FOLDER, _payload(tmp_path / "unpacked"), tmp_path / "capture")
    assert report.read_bytes() == b"do not overwrite"


def test_ambiguous_unpack_directory_is_not_inspected(tmp_path: Path) -> None:
    (tmp_path / "onefile_42_a").mkdir()
    (tmp_path / "onefile_42_b").mkdir()
    with pytest.raises(RuntimeError, match="multiple"):
        nuitka_build._find_unpacked((tmp_path,), 42)


@pytest.mark.skipif(os.name != "nt", reason="PE version from the installed Windows runtime")
def test_reads_installed_python_file_version() -> None:
    dll = Path(sys.base_prefix) / f"python3{sys.version_info.minor}.dll"
    version = inventory.file_version(dll)
    assert version is not None and version.startswith(f"3.{sys.version_info.minor}.")


def test_checks_custom_root_and_refuses_missing_directory(isolated: Path, tmp_path: Path) -> None:
    custom = tmp_path / "custom"
    assert not isolated.exists()
    assert licences_check.main(custom) == 1
    _build(custom / FOLDER, _payload(tmp_path / "unpacked"), tmp_path / "capture")
    assert licences_check.main(custom) == 0
    inventory.report_path(custom / FOLDER).unlink()
    assert licences_check.main(custom) == 1


def test_checked_release_exports_clean_module_json_and_rejects_stale_evidence(
    isolated: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    custom = tmp_path / "custom"
    folder = custom / FOLDER
    _build(folder, _payload(tmp_path / "unpacked"), tmp_path / "capture")
    assert licences_check.main(custom, module="engine") == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert [module["id"] for module in data["modules"]] == ["engine"]
    assert "Windows inventory" in captured.err
    assert "records cover" in captured.err
    (folder / "ProtoBench.exe").write_bytes(b"other")
    assert licences_check.main(custom, module="core") == 1
    captured = capsys.readouterr()
    assert not captured.out and "stale inventory" in captured.err
    output = tmp_path / "reports"
    assert licences_check.main(custom, collect=output, module="core") == 1
    assert not output.exists()


def test_explicit_nuitka_root_does_not_hide_stale_linux_notices(
    isolated: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    custom = tmp_path / "custom"
    _build(custom / FOLDER, _payload(tmp_path / "unpacked"), tmp_path / "capture")
    folder = (
        licences_check.RELEASE_DIR / "ProtoBench-0.1-pyinstaller-6.22.3-python3.12-linux-x86_64"
    )
    (folder / "_internal").mkdir(parents=True)
    (folder / "ProtoBench").write_bytes(b"program")
    (folder / "_internal/base_library.zip").write_bytes(b"library")
    assert licences_check.main(custom, module="engine") == 1
    captured = capsys.readouterr()
    assert not captured.out and "PyInstaller licence catalogue" in captured.err


def test_unexpected_contents_protected_before_rebuild(tmp_path: Path) -> None:
    folder = tmp_path / FOLDER
    folder.mkdir()
    (folder / "ProtoBench.exe").touch()
    (folder / "foreign.txt").write_bytes(b"retain")
    with pytest.raises(RuntimeError, match="unexpected files"):
        inventory.check_destination(folder)
    assert (folder / "foreign.txt").read_bytes() == b"retain"


def test_windows_build_with_open_gaps_keeps_report_out_of_zip(
    isolated: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from buildtools import frozen_serial_smoke

    root = _payload(tmp_path / "unpacked")
    (root / "unknown.dll").write_bytes(b"unverified")

    def inspect(
        _exe: Path, _plan: object, *, edition: str, capture: Callable[[Path], None]
    ) -> list[str]:
        assert edition == "client"
        capture(root)
        return ["captured"]

    monkeypatch.setattr(nuitka_build, "inspect_running_onefile", inspect)
    monkeypatch.setattr(nuitka_build, "check_elf", lambda *_: [])
    monkeypatch.setattr(nuitka_build, "_verify_locale_theme_start", lambda *_: [])
    monkeypatch.setattr(frozen_serial_smoke, "run", lambda *_a, **_kw: ())
    monkeypatch.setattr(package, "check_windows_version", lambda *_: None)
    monkeypatch.setattr(package, "exe_name", lambda: "ProtoBench.exe")
    monkeypatch.setattr(package, "check_start", lambda *_: "OK")
    exe = tmp_path / "ProtoBench.exe"
    exe.write_bytes(b"executable")
    (tmp_path / "entry.sha256").write_text(ENTRY_DIGEST, encoding="ascii")
    target = package.Target("0.1.0.0", "6.22.3", "3.12", "windows", "x86_64")
    folder = nuitka_build._verify_and_place(
        exe, target, "4.3.5", None, "client", isolated, False, tmp_path
    )
    assert inventory.report_path(folder).is_file()
    with ZipFile(folder.with_name(folder.name + ".zip")) as archive:
        files = [name for name in archive.namelist() if not name.endswith("/")]
        assert files == [folder.name + "/ProtoBench.exe"]
    assert licences_check.main() == 1


def test_old_notices_and_unexpected_hardlinks_are_detected(isolated: Path, tmp_path: Path) -> None:
    root = _payload(tmp_path / "unpacked")
    text = root / "protobench/resources/licences/MIT.txt"
    text.write_bytes(b"stale")
    _build(isolated / FOLDER, root, tmp_path / "capture")
    assert licences_check.main() == 1
    root = _payload(tmp_path / "other-unpacked")
    external = tmp_path / "other"
    external.write_bytes(b"private")
    (root / "extra.dll").hardlink_to(external)
    with pytest.raises(RuntimeError, match="hard link"):
        inventory.Snapshot(tmp_path / "second").capture(root)
    assert external.read_bytes() == b"private"


def test_only_observed_development_packages_are_indexed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(inventory, "runtime_closure", lambda: {"numpy"})
    seen: set[str] = set()

    def sources(_sizes: set[int], packages: set[str]) -> tuple[()]:
        seen.update(packages)
        return ()

    monkeypatch.setattr(inventory, "_wheel_sources", sources)
    inventory.source_index(set(), ["ast_serialize/native.pyd", "mypy/plugin.pyd"])
    assert seen == {"ast-serialize", "mypy", "numpy"}


def test_windows_zip_accepts_standard_archive_or_just_executable(
    isolated: Path, tmp_path: Path
) -> None:
    folder = isolated / (FOLDER + "-extended")
    _build(folder, _payload(tmp_path / "unpacked"), tmp_path / "capture")
    package.zip_folder(folder)
    assert licences_check.main() == 0
    with ZipFile(folder.with_name(folder.name + ".zip"), "w") as archive:
        archive.writestr(folder.name + "/ProtoBench.exe", b"compiled")
    assert licences_check.main() == 0


@pytest.mark.parametrize("case", ["stale", "size", "extra", "path", "link", "corrupt"])
def test_windows_zip_must_match_the_current_onefile(
    isolated: Path, tmp_path: Path, case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = isolated / FOLDER
    _build(folder, _payload(tmp_path / "unpacked"), tmp_path / "capture")
    path = folder.with_name(folder.name + ".zip")
    name = ("other" if case == "path" else folder.name) + "/ProtoBench.exe"
    with ZipFile(path, "w") as archive:
        member = ZipInfo(name)
        if case == "link":
            member.create_system = 3
            member.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(member, {"stale": b"obsolete", "size": b"x"}.get(case, b"compiled"))
        if case == "extra":
            archive.writestr(folder.name + "/extra.dll", b"extra")
    if case == "corrupt":
        path.write_bytes(b"broken")
    if case == "size":
        monkeypatch.setattr(ZipFile, "open", lambda *_a, **_kw: pytest.fail("opened stale entry"))
    before = path.read_bytes()
    assert licences_check.main() == 1
    assert path.read_bytes() == before


def test_windows_zip_alone_requires_report(isolated: Path) -> None:
    isolated.mkdir()
    with ZipFile(isolated / (FOLDER + ".zip"), "w") as archive:
        archive.writestr(FOLDER + "/ProtoBench.exe", b"compiled")
    assert licences_check.main() == 1


MSVCP = "numpy.libs/msvcp140-a4c2229bdc2a2a630acdc095b4d86008.dll"


@pytest.mark.parametrize(
    ("path", "provider", "version", "relative", "pe", "record"),
    [
        ("python312.dll", "python", "3.12.0", "python312.dll", "3.12.150.1013", "python-windows"),
        ("libffi-8.dll", "python", "3.12.0", "DLLs/libffi-8.dll", None, "libffi-windows"),
        (
            "msvcp140.dll",
            "msvc-redist",
            "14.51.36247.0",
            "Microsoft.VC145.CRT/msvcp140.dll",
            "14.51.36247.0",
            "msvc-windows",
        ),
        (
            "vcruntime140_1.dll",
            "python",
            "3.12.0",
            "vcruntime140_1.dll",
            "14.34.31938.0",
            "msvc-windows",
        ),
        (
            "shiboken6/msvcp140_codecvt_ids.dll",
            "shiboken6",
            "6.9.3",
            "shiboken6/msvcp140_codecvt_ids.dll",
            "14.44.35211.0",
            "msvc-windows",
        ),
        (MSVCP, "numpy", "2.5.5", MSVCP, "14.40.33810.0", "msvc-windows"),
    ],
)
def test_windows_runtime_attribution_requires_matching_source_and_version(
    path: str, provider: str, version: str, relative: str, pe: str | None, record: str
) -> None:
    catalogue = load_licences((package.RESOURCES / "licences.toml").read_bytes())
    files = licences_check.FileRecords(catalogue, windows=True)
    source = inventory.Source(provider, version, relative)

    def row(origin: inventory.Source, file_version: str | None) -> dict[str, object]:
        return inventory._native_row(path, "b" * 64, file_version, [origin], files)

    assert row(source, pe)["records"] == [record]
    assert not row(source, pe)["problems"]
    assert row(inventory.Source(provider, "99", relative), pe)["problems"]
    assert row(inventory.Source("other", version, relative), pe)["problems"]
    assert row(inventory.Source(provider, version, "unexpected.dll"), pe)["problems"]
    if record == "msvc-windows":
        assert row(source, "98.0.0.0")["problems"]
        if provider != "msvc-redist":
            assert row(source, "14.51.36247.0")["problems"]


@pytest.mark.parametrize("damage", ["", "bytes", "version", "source", "missing", "renamed"])
def test_compiled_module_needs_independent_digest_and_version(
    isolated: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    root = _payload(tmp_path / "unpacked")
    (root / ENTRY).unlink()
    entry = root / ("other.dll" if damage == "renamed" else ENTRY)
    if damage != "missing":
        entry.write_bytes(b"changed" if damage == "bytes" else b"generated")
    monkeypatch.setattr(
        inventory, "file_version", lambda _p: "9.9.9.9" if damage == "version" else VERSION
    )
    folder = isolated / FOLDER
    folder.mkdir(parents=True)
    exe = folder / "ProtoBench.exe"
    exe.write_bytes(b"compiled")
    report = inventory.report_path(folder)
    snapshot = inventory.Snapshot(tmp_path / "check")
    snapshot.capture(root)
    digest = hashlib.sha256(b"generated").hexdigest()
    snapshot.write(exe, report, "4.3.5", entry_sha256=None if damage == "source" else digest)

    problems = inventory.check(
        folder, load_licences((package.RESOURCES / "licences.toml").read_bytes())
    )
    if damage:
        assert problems
    else:
        assert not problems
        doc = json.loads(report.read_bytes())
        row = next(item for item in doc["native"] if item["path"] == ENTRY)
        assert row["sources"] == [{"provider": "protobench", "version": VERSION, "path": ENTRY}]
        assert row["records"] == ["protobench"]
        assert row["sha256"] == digest == doc["entry_sha256"]
        row["sha256"] = "a" * 64
        doc.pop("checksum")
        doc["checksum"] = inventory._checksum(doc)
        report.write_text(json.dumps(doc), encoding="utf-8")
        assert licences_check.main() == 1


def test_windows_redist_source_requires_installed_release_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "Redist"
    name = "msvcp140.dll"
    for relative in ("System32", "x64/Microsoft.VC145.DebugCRT", "x86/Microsoft.VC145.CRT"):
        path = root / relative / name
        path.parent.mkdir(parents=True)
        path.write_bytes(b"unverified")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(inventory, "_redist_directories", lambda: iter([root]))
    monkeypatch.setattr(inventory, "file_version", lambda _: "14.51.36247.0")
    assert not list(inventory._redist_sources({name}))

    dll = root / "x64" / "Microsoft.VC145.CRT" / name
    dll.parent.mkdir(parents=True)
    dll.write_bytes(b"crt")
    assert list(inventory._redist_sources({name})) == [
        (
            hashlib.sha256(b"crt").hexdigest(),
            inventory.Source("msvc-redist", "14.51.36247.0", "Microsoft.VC145.CRT/msvcp140.dll"),
        )
    ]


def test_entry_plugin_writes_digest_once_from_compiler_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from buildtools.nuitka_entry_plugin import EntryDigestPlugin

    entry = tmp_path / ENTRY
    entry.write_bytes(b"generated")
    target = tmp_path / "entry.sha256"
    monkeypatch.setenv("PROTOBENCH_ENTRY_DIGEST", str(target))
    plugin = EntryDigestPlugin()
    with pytest.raises(RuntimeError, match="standalone entry"):
        plugin.onStandaloneBinary(str(tmp_path / "unrelated.dll"))
    plugin.onStandaloneBinary(str(entry))
    assert target.read_bytes() == ENTRY_DIGEST.encode()
    with pytest.raises(FileExistsError):
        plugin.onStandaloneBinary(str(entry))


@pytest.mark.parametrize(
    ("path", "provider", "version", "source"),
    [
        (PLUGIN, "pyside6-essentials", "6.9.3", "PySide6/plugins/platforms/qwindows.dll"),
        ("qt6core.dll", "pyside6-essentials", "6.9.3", "PySide6/Qt6Core.dll"),
        ("pyside6.abi3.dll", "pyside6-essentials", "6.9.3", "PySide6/pyside6.abi3.dll"),
        ("PySide6/QtCore.pyd", "pyside6-essentials", "6.9.3", "PySide6/QtCore.pyd"),
        ("shiboken6.abi3.dll", "shiboken6", "6.9.3", "shiboken6/shiboken6.abi3.dll"),
        ("hid.pyd", "hidapi", "0.16.0", "hid.cp312-win_amd64.pyd"),
        ("numpy/random/mtrand.pyd", "numpy", "2.5.5", "numpy/random/mtrand.cp312-win_amd64.pyd"),
        (
            "numpy.libs/libscipy_openblas64_-4e39871015dc1470c682dc512497ee22.dll",
            "numpy",
            "2.5.5",
            "numpy.libs/libscipy_openblas64_-4e39871015dc1470c682dc512497ee22.dll",
        ),
    ],
)
def test_native_aliases_retain_the_original_path_provider_and_version(
    path: str, provider: str, version: str, source: str
) -> None:
    catalogue = load_licences((package.RESOURCES / "licences.toml").read_bytes())
    files = licences_check.FileRecords(catalogue, windows=True)

    def issues(destination: str, origin: inventory.Source) -> object:
        return inventory._native_row(destination, "c" * 64, None, [origin], files)["problems"]

    installed = inventory.Source(provider, version, source)
    assert not issues(path, installed)
    assert issues(path, inventory.Source("other", version, source))
    assert issues(path, inventory.Source(provider, "different", source))
    assert issues("unexpected/" + path, installed)
    if path == PLUGIN:
        assert issues(
            path, inventory.Source(provider, version, source.replace("qwindows", "qminimal"))
        )


def test_missing_redist_points_to_the_developer_shell() -> None:
    components = load_licences((package.RESOURCES / "licences.toml").read_bytes())
    records = licences_check.FileRecords(components, windows=True)
    row = inventory._native_row("MSVCP140.dll", "a" * 64, "14.51.36247.0", [], records)
    assert "VCToolsRedistDir" in str(row["problems"])
