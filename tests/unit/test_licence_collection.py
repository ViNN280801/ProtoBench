"""Validate the source licences independently of the installed application."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RESOURCES = Path("packages/ui/src/protobench_ui/resources")
sys.path.insert(0, str(ROOT))

from buildtools import licence_collection as collection  # noqa: E402
from protobench.application.licences import LicencesError  # noqa: E402


def test_collection_is_self_contained_and_deduplicated(tmp_path: Path) -> None:
    output = tmp_path / "notices"
    collection.collect(ROOT, output)
    folders = {p.name for p in output.iterdir()}
    assert folders == {
        "all",
        "desktop",
        "core",
        "frames",
        "transports",
        "observation",
        "storage",
        "engine",
        "ui",
    }
    merged: set[str] = set()
    all_ids: set[str] = set()
    for folder in sorted(output.iterdir()):
        data = json.loads((folder / "manifest.json").read_text("utf-8"))
        overview = (folder / "NOTICES.txt").read_text("utf-8")
        assert "Source catalogue" in overview
        for item in data["modules"]:
            assert f"Module {item['id']}" in overview
        records = {r["id"]: r for r in data["components"]}
        assert len(records) == len(data["components"])
        if folder.name != "all":
            merged.update(records)
        for row in records.values():
            assert row["source"] and row["version"] != "build" and row["licence"]
            assert overview.count(f"[{row['id']}] {row['name']} ") == 1
            assert row["source"] in overview and row["licence"] in overview
            for name in (row["text"], *row["extra_texts"]):
                assert f"texts/{name}" in overview
                payload = (folder / "texts" / name).read_bytes()
                assert payload == (ROOT / RESOURCES / "licences" / name).read_bytes()
                assert data["texts"][name] == hashlib.sha256(payload).hexdigest()
        assert sorted(data["texts"]) == sorted(p.name for p in (folder / "texts").iterdir())
        if folder.name == "all":
            all_ids = set(records)
            assert len(data["modules"]) == 8
        if folder.name == "transports":
            assert "Optional [usb]" in overview
            assert "sys_platform != 'linux'" in overview
        if folder.name == "storage":
            assert "CNRI-Python.txt" in data["texts"]
            assert "reveng-crc-catalogue.txt" in data["texts"]
            assert "regex" not in data["modules"][0]["required"]
            assert "regex" in data["modules"][0]["extras"]["regex"]["components"]
        if folder.name == "engine":
            assert set(data["texts"]) == {"MIT.txt", "reveng-crc-catalogue.txt"}
    assert all_ids == merged
    standalone = tmp_path / "standalone"
    collection.collect(ROOT, standalone, "transports")
    for file in (standalone / "transports").rglob("*"):
        if file.is_file():
            assert file.read_bytes() == (output / file.relative_to(standalone)).read_bytes()


def test_standalone_ui_collection_matches_the_embedded_window(tmp_path: Path) -> None:
    from protobench_ui.application.licence_modules import ui_licences
    from protobench_ui.application.licences import load_licences
    from protobench_ui.resource_files import read_resource

    output = tmp_path / "notices"
    collection.collect(ROOT, output, "ui")
    data = json.loads((output / "ui/manifest.json").read_text("utf-8"))
    records = {item["id"] for item in data["components"]}
    ui = ui_licences(load_licences(read_resource("licences.toml")))
    assert records == {c.id for c in ui.components}
    assert {"protobench-ui", "pyside6", "qt6", "protobench-icons"} <= records
    assert not {"protobench", "nuitka-runtime", "hidapi"} & records
    assert {"GPL-3.0.txt", "LGPL-3.0.txt", "MIT.txt"} <= data["texts"].keys()


def test_single_module_and_existing_output(tmp_path: Path) -> None:
    output = tmp_path / "notices"
    collection.collect(ROOT, output, "core")
    assert [p.name for p in output.iterdir()] == ["core"]
    assert (output / "core/texts/MIT.txt").is_file()
    with pytest.raises(FileExistsError):
        collection.collect(ROOT, output)
    assert [p.name for p in output.iterdir()] == ["core"]
    with pytest.raises(LicencesError):
        collection.collect(ROOT, tmp_path / "unknown", "../unknown")


def _checkout(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    resources = RESOURCES
    shutil.copytree(ROOT / resources / "licences", source / resources / "licences")
    for path in [
        ROOT / resources / "licences.toml",
        ROOT / "uv.lock",
        ROOT / "pyproject.toml",
        ROOT / "LICENSE",
        *ROOT.glob("packages/*/pyproject.toml"),
        *ROOT.glob("packages/*/LICENSE"),
        *ROOT.glob("packages/*/reveng-crc-catalogue.txt"),
    ]:
        dest = source / path.relative_to(ROOT)
        dest.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(path, dest)
    return source


@pytest.mark.parametrize(
    ("file", "old", "new"),
    [
        ("packages/ui/pyproject.toml", "psutil", "other"),
        ("packages/engine/pyproject.toml", "protobench-storage", "protobench-observation"),
        ("packages/transports/pyproject.toml", "sys_platform !=", "sys_platform =="),
        ("packages/storage/pyproject.toml", "PyYAML", "other"),
        ("packages/core/LICENSE", "MIT License", "Changed"),
        (f"{RESOURCES}/licences.toml", 'version = "build"', 'version = "stale"'),
        (
            f"{RESOURCES}/licences.toml",
            '"pyside6-essentials", "pyside6"',
            '"pyside6-essentials", "other"',
        ),
        (
            "pyproject.toml",
            "protobench-core = { workspace = true }",
            "protobench-core = { workspace = false }",
        ),
        ("packages/frames/reveng-crc-catalogue.txt", "CRC", "Other"),
        ("uv.lock", 'version = "7.1.0"', 'version = "7.1.1"'),
        (f"{RESOURCES}/licences.toml", 'text = "MIT.txt"', 'text = "../MIT.txt"'),
        (f"{RESOURCES}/licences/CNRI-Python.txt", "", ""),
    ],
)
def test_stale_or_missing_evidence_prevents_publication(
    tmp_path: Path, file: str, old: str, new: str
) -> None:
    source = _checkout(tmp_path)
    changed = source / file
    if old:
        text = changed.read_text("utf-8")
        assert old in text
        changed.write_text(text.replace(old, new, 1), "utf-8")
    else:
        changed.unlink()
    with pytest.raises(LicencesError):
        collection.collect(source, tmp_path / "result")
    assert not (tmp_path / "result").exists()


def test_collection_cli_needs_only_the_checkout_and_standard_library(tmp_path: Path) -> None:
    cmd = [sys.executable, "-B", "-S", "-m", "buildtools.licence_collection"]
    result = subprocess.run([*cmd, "--module", "engine"], cwd=ROOT, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert [m["id"] for m in data["modules"]] == ["engine"]
    assert "reveng-crc-catalogue" in data["modules"][0]["transitive"]
    assert "protobench-observation" not in data["modules"][0]["required"]
    result = subprocess.run([*cmd, "--module", "bad"], cwd=ROOT, capture_output=True, timeout=15)
    assert result.returncode == 2
    for name in ("all", "storage", "ui"):
        args = [] if name == "all" else ["--module", name]
        result = subprocess.run(
            [*cmd, "--collect", tmp_path / name, *args], cwd=ROOT, capture_output=True, timeout=15
        )
        assert result.returncode == 0, result.stderr
        assert (tmp_path / name / name / "manifest.json").is_file()


def _linux_release(release: Path, version: str = "0.1.0.0", *, notices: bool = True) -> Path:
    folder = release / f"ProtoBench-{version}-pyinstaller-6.22.3-python3.12-linux-x86_64"
    internal = folder / "_internal"
    internal.mkdir(parents=True)
    (folder / "ProtoBench").write_bytes(b"program")
    (internal / "base_library.zip").write_bytes(b"library")
    if notices:
        source = ROOT / RESOURCES
        resources = internal / "protobench/resources"
        shutil.copytree(source / "licences", resources / "licences")
        shutil.copyfile(source / "licences.toml", resources / "licences.toml")
    return folder


@pytest.mark.parametrize(
    ("path", "action"),
    [
        ("licences.toml", "missing"),
        ("licences.toml", "stale"),
        ("licences/MIT.txt", "stale"),
        ("licences/GPL-3.0.txt", "missing"),
        ("licences/CNRI-Python.txt", "stale"),
        ("licences/unexpected.txt", "extra"),
        ("", "placeholder"),
        ("", "no payload"),
        ("", "no executable"),
        ("", "empty library"),
    ],
)
def test_linux_export_rejects_any_incomplete_release(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    path: str,
    action: str,
) -> None:
    from buildtools import licences_check

    release = tmp_path / "release"
    monkeypatch.setattr(licences_check, "RELEASE_DIR", release)
    monkeypatch.setattr(licences_check, "built_distributions", lambda _: set())
    _linux_release(release)
    folder = _linux_release(release, "0.1.0.1", notices=action != "placeholder")
    file = folder / "_internal/protobench/resources" / path
    if action == "missing":
        file.unlink()
    elif action in ("stale", "extra"):
        file.write_bytes(b"stale text")
    elif action == "no payload":
        (folder / "_internal").rename(tmp_path / "detached")
    elif action == "no executable":
        (folder / "ProtoBench").unlink()
    elif action == "empty library":
        (folder / "_internal/base_library.zip").write_bytes(b"")
    assert licences_check.main(module="core") == 1
    captured = capsys.readouterr()
    assert not captured.out and folder.name in captured.err
    assert "PyInstaller" in captured.err
    target = tmp_path / "out"
    assert licences_check.main(collect=target) == 1
    assert not target.exists()


def test_linux_release_audit_still_gates_a_single_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from buildtools import licences_check

    target = tmp_path / "out"
    release = tmp_path / "release"
    monkeypatch.setattr(licences_check, "RELEASE_DIR", release)
    _linux_release(release)
    # An explicit root must contain a verified Windows Nuitka release.
    assert licences_check.main(release, collect=target) == 1
    assert not target.exists()
    assert licences_check.main(collect=target, module="core") == 0
    assert (target / "core/texts/MIT.txt").is_file()
    monkeypatch.setattr(licences_check, "runtime_closure", lambda: {"missing-distribution"})
    other = tmp_path / "other"
    assert licences_check.main(collect=other, module="engine") == 1
    assert not other.exists()


def test_a_matching_manifest_and_metadata_cannot_hide_a_missing_dependency(
    tmp_path: Path,
) -> None:
    source = _checkout(tmp_path)
    manifest = source / "packages/engine/pyproject.toml"
    project = manifest.read_text("utf-8")
    stale = project.replace('    "protobench-frames==0.1.0.0.dev0",', "")
    assert stale != project
    manifest.write_text(stale, "utf-8")
    path = source / "uv.lock"
    lock = path.read_text("utf-8")
    prefix, package = lock.split('name = "protobench-engine"\nversion', 1)
    edge = '    { name = "protobench-frames", editable = "packages/frames" },'
    assert edge in package
    path.write_text(
        prefix + 'name = "protobench-engine"\nversion' + package.replace(edge, "", 1), "utf-8"
    )
    with pytest.raises(LicencesError):
        collection.collect(source, tmp_path / "result")


def test_audit_without_builds_checks_sources_but_cannot_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from buildtools import licences_check

    release = tmp_path / "release"
    monkeypatch.setattr(licences_check, "RELEASE_DIR", release)
    assert licences_check.main() == 0
    output = tmp_path / "reports"
    assert licences_check.main(collect=output) == 1
    assert not output.exists()
    capsys.readouterr()
    assert licences_check.main(module="core") == 1
    captured = capsys.readouterr()
    assert not captured.out and "no checked release" in captured.err
    # Empty and unknown folders cannot serve as evidence of a checked package.
    (release / "unrecognised" / "_internal").mkdir(parents=True)
    (release / "ProtoBench-test-pyinstaller-6.22.3-python3.12-linux-x86_64" / "_internal").mkdir(
        parents=True
    )
    assert licences_check.main(collect=output, module="core") == 1
    assert not output.exists()
