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
    }
    merged: set[str] = set()
    all_ids: set[str] = set()
    for folder in sorted(output.iterdir()):
        data = json.loads((folder / "manifest.json").read_text("utf-8"))
        records = {r["id"]: r for r in data["components"]}
        assert len(records) == len(data["components"])
        if folder.name != "all":
            merged.update(records)
        for row in records.values():
            assert row["source"] and row["version"] != "build" and row["licence"]
            for name in (row["text"], *row["extra_texts"]):
                payload = (folder / "texts" / name).read_bytes()
                assert payload == (ROOT / "src/protobench/resources/licences" / name).read_bytes()
                assert data["texts"][name] == hashlib.sha256(payload).hexdigest()
        assert sorted(data["texts"]) == sorted(p.name for p in (folder / "texts").iterdir())
        if folder.name == "all":
            all_ids = set(records)
            assert len(data["modules"]) == 7
        if folder.name == "storage":
            assert "CNRI-Python.txt" in data["texts"]
            assert "reveng-crc-catalogue.txt" in data["texts"]
            assert "regex" not in data["modules"][0]["required"]
            assert "regex" in data["modules"][0]["extras"]["regex"]["components"]
        if folder.name == "engine":
            assert set(data["texts"]) == {"MIT.txt", "reveng-crc-catalogue.txt"}
    assert all_ids == merged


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


@pytest.mark.parametrize(
    ("file", "old", "new"),
    [
        ("packages/engine/pyproject.toml", "protobench-storage", "protobench-observation"),
        ("packages/transports/pyproject.toml", "sys_platform !=", "sys_platform =="),
        ("packages/storage/pyproject.toml", "PyYAML", "other"),
        ("packages/core/LICENSE", "MIT License", "Changed"),
        ("packages/frames/reveng-crc-catalogue.txt", "CRC", "Other"),
        ("uv.lock", 'version = "7.1.0"', 'version = "7.1.1"'),
        ("src/protobench/resources/licences.toml", 'text = "MIT.txt"', 'text = "../MIT.txt"'),
        ("src/protobench/resources/licences/CNRI-Python.txt", "", ""),
    ],
)
def test_stale_or_missing_evidence_prevents_publication(
    tmp_path: Path, file: str, old: str, new: str
) -> None:
    source = tmp_path / "source"
    resources = Path("src/protobench/resources")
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
    for name in ("all", "storage"):
        args = [] if name == "all" else ["--module", name]
        result = subprocess.run(
            [*cmd, "--collect", tmp_path / name, *args], cwd=ROOT, capture_output=True, timeout=15
        )
        assert result.returncode == 0, result.stderr
        assert (tmp_path / name / name / "manifest.json").is_file()


def test_release_audit_still_gates_a_single_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from buildtools import licences_check

    target = tmp_path / "out"
    monkeypatch.setattr(licences_check, "RELEASE_DIR", tmp_path / "empty" / "release")
    assert licences_check.main(collect=target, module="core") == 0
    assert (target / "core/texts/MIT.txt").is_file()
    monkeypatch.setattr(licences_check, "runtime_closure", lambda: {"missing-distribution"})
    other = tmp_path / "other"
    assert licences_check.main(collect=other, module="engine") == 1
    assert not other.exists()
