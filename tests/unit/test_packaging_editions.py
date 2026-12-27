"""Two-edition packaging: public client cleanliness and extended bundled library."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from support import needs_symlinks

from protobench import lazy
from protobench.application.protocol_editor import Draft, Row
from protobench.domain.model.experiment import (
    CleanupBlock,
    ExperimentDocument,
    LogStep,
    ProtocolRef,
    Role,
    SendSpec,
    SendStep,
)
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.protocol_editor import EditorFiles

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import deploy  # noqa: E402
from buildtools import frozen_serial_smoke, package  # noqa: E402

pytestmark = pytest.mark.unit

PROTOCOLS = (
    ("proto_alpha", "2024-01-15", "10"),
    ("proto_beta", "2025-03-02", "20"),
)


def _draft(protocol_id: str, version: str, code: str) -> Draft:
    row = Row("commands", "read")
    return (
        Draft.new("Synthetic demo", "0.1.0.0")
        .add(row, "Read")
        .change(row, "code", code)
        .change(Row(), "protocol.id", protocol_id)
        .change(Row(), "protocol.version", version)
        .change(
            Row(),
            "defaults.layout.blocks",
            [
                {"id": "start", "kind": "const", "bytes": "02"},
                {"id": "cmd", "kind": "code"},
                {
                    "id": "sum",
                    "kind": "checksum",
                    "algorithm": "XOR",
                    "range": {"from": "cmd", "to": "cmd"},
                },
                {"id": "end", "kind": "const", "bytes": "03"},
            ],
        )
    )


def _program_model(protocol_id: str, version: str, ref_file: str) -> ExperimentDocument:
    return ExperimentDocument(
        id=f"prog_{protocol_id}",
        name="Synthetic starter program",
        app_version="0.1.0.0",
        roles=(
            Role(
                "meter",
                ProtocolRef(id=protocol_id, version=version, file=ref_file),
                response_timeout_ms=1000,
                cleanup=CleanupBlock(
                    deadline_ms=5000,
                    steps=(LogStep(id="c_log", message="done"),),
                ),
            ),
        ),
        program=(SendStep(id="s_read", send=SendSpec(role="meter", command="read")),),
    )


def _encode_program(model: ExperimentDocument) -> bytes:
    codec = ExperimentCodec(lazy.load)
    return codec.encode(codec.from_model(model))


def _write_program_manifest(path: Path, items: list[dict[str, Any]]) -> None:
    path.write_text(json.dumps({"entries": items}), encoding="utf-8")


def _make_input(tmp_path: Path) -> Path:
    lib = tmp_path / "libinput"
    lib.mkdir(parents=True, exist_ok=True)
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "user-library")
    protocol_items: list[dict[str, Any]] = []
    program_items: list[dict[str, Any]] = []
    for pid, version, code in PROTOCOLS:
        draft = _draft(pid, version, code)
        stored = files.save(draft, tmp_path / "saves" / f"{pid}.json", None)
        shutil.copy2(tmp_path / "saves" / f"{pid}.json", lib / f"{pid}.json")
        doc = files.codec.validate(draft.tree())
        assert stored.digest == doc.digest
        assert doc.root.tree()["protocol"]["version"] == version
        protocol_items.append(
            {
                "kind": "protocol",
                "id": pid,
                "version": version,
                "digest": doc.digest,
                "path": f"{pid}.json",
            }
        )
        key = f"prog_{pid}"
        raw = _encode_program(_program_model(pid, version, f"{pid}.json"))
        (lib / f"{key}.json").write_bytes(raw)
        program_items.append(
            {
                "kind": "program",
                "id": key,
                "version": "r1",
                "digest": hashlib.sha256(raw).hexdigest(),
                "path": f"{key}.json",
            }
        )
    (lib / "manifest.json").write_text(json.dumps({"entries": protocol_items}), encoding="utf-8")
    _write_program_manifest(lib / "programs_manifest.json", program_items)
    return lib


def _replace_program(lib: Path, program_key: str, model: ExperimentDocument) -> None:
    raw = _encode_program(model)
    filename = f"{program_key}.json"
    (lib / filename).write_bytes(raw)
    manifest_path = lib / "programs_manifest.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    for item in data["entries"]:
        if item["id"] == program_key:
            item["digest"] = hashlib.sha256(raw).hexdigest()
            item["path"] = filename
    manifest_path.write_text(json.dumps(data), encoding="utf-8")


def _mutate_manifest_case(lib: Path, case: str) -> None:
    if case == "bad_program_digest":
        path = lib / "programs_manifest.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["entries"][0]["digest"] = "0" * 64
        _write_program_manifest(path, data["entries"])
    elif case == "wrong_protocol_version":
        path = lib / "manifest.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["entries"][0]["version"] = "1999-01-01"
        path.write_text(json.dumps(data), encoding="utf-8")
    elif case == "empty_protocols":
        (lib / "manifest.json").write_text('{"entries": []}', encoding="utf-8")
    elif case == "empty_programs":
        _write_program_manifest(lib / "programs_manifest.json", [])
    elif case == "overlap_protocol_program_path":
        path = lib / "manifest.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["entries"][0]["path"] = "prog_proto_beta.json"
        path.write_text(json.dumps(data), encoding="utf-8")
    else:
        raise AssertionError(f"unknown manifest case {case}")


def _rewrite_program_bytes(lib: Path, program_key: str, raw: bytes) -> None:
    filename = f"{program_key}.json"
    (lib / filename).write_bytes(raw)
    manifest_path = lib / "programs_manifest.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    for item in data["entries"]:
        if item["id"] == program_key:
            item["digest"] = hashlib.sha256(raw).hexdigest()
    manifest_path.write_text(json.dumps(data), encoding="utf-8")


def _mutate_ref_case(lib: Path, case: str) -> None:
    if case == "bad_ref_id":
        base = _program_model("proto_alpha", "2024-01-15", "proto_alpha.json")
        bad_role = replace(
            base.roles[0],
            protocol=ProtocolRef(id="missing_proto", file="missing_proto.json"),
        )
        _replace_program(lib, "prog_proto_alpha", replace(base, roles=(bad_role,)))
    elif case in ("ref_file_parent", "ref_file_empty"):
        raw = (lib / "prog_proto_alpha.json").read_bytes()
        tree = json.loads(raw.decode("utf-8"))
        tree["roles"][0]["protocol"]["file"] = (
            "../proto_alpha.json" if case == "ref_file_parent" else ""
        )
        _rewrite_program_bytes(lib, "prog_proto_alpha", json.dumps(tree).encode("utf-8"))
    else:
        bad_file = {
            "ref_file_nested": "sub/proto_alpha.json",
            "ref_file_wrong": "proto_beta.json",
            "ref_file_mismatch": "proto_alpha.json.bak",
        }[case]
        _replace_program(
            lib, "prog_proto_alpha", _program_model("proto_alpha", "2024-01-15", bad_file)
        )


def _mutate_case(lib: Path, case: str, tmp_path: Path) -> Path:
    if case in (
        "bad_program_digest",
        "wrong_protocol_version",
        "empty_protocols",
        "empty_programs",
        "overlap_protocol_program_path",
    ):
        _mutate_manifest_case(lib, case)
    elif case in (
        "bad_ref_id",
        "ref_file_parent",
        "ref_file_empty",
        "ref_file_nested",
        "ref_file_wrong",
        "ref_file_mismatch",
    ):
        _mutate_ref_case(lib, case)
    elif case == "missing_manifest":
        (lib / "manifest.json").unlink()
    elif case == "missing_programs_manifest":
        (lib / "programs_manifest.json").unlink()
    elif case == "extra_vectors":
        (lib / "vectors.json").write_text("{}", encoding="utf-8")
    elif case == "extra_ds_store":
        (lib / ".DS_Store").write_bytes(b"stray")
    elif case == "extra_subdir":
        (lib / "extra_subdir").mkdir()
    elif case == "symlink_file":
        outside = tmp_path / "outside.json"
        outside.write_bytes((lib / "proto_alpha.json").read_bytes())
        (lib / "proto_alpha.json").unlink()
        (lib / "proto_alpha.json").symlink_to(outside)
    elif case == "symlink_input":
        link = tmp_path / "lib_link"
        link.symlink_to(lib, target_is_directory=True)
        return link
    elif case == "missing_input":
        return tmp_path / "does_not_exist"
    elif case == "file_input":
        target = tmp_path / "plain_file"
        target.write_bytes(b"x")
        return target
    else:
        raise AssertionError(f"unknown case {case}")
    return lib


@pytest.mark.parametrize(
    "case",
    [
        "missing_manifest",
        "missing_programs_manifest",
        "extra_vectors",
        "extra_ds_store",
        "extra_subdir",
        "bad_program_digest",
        "wrong_protocol_version",
        "bad_ref_id",
        "ref_file_parent",
        "ref_file_empty",
        "ref_file_nested",
        "ref_file_wrong",
        "ref_file_mismatch",
        "empty_protocols",
        "empty_programs",
        pytest.param("symlink_file", marks=needs_symlinks),
        pytest.param("symlink_input", marks=needs_symlinks),
        "missing_input",
        "file_input",
        "overlap_protocol_program_path",
    ],
)
def test_validate_library_input_refusals(tmp_path: Path, case: str) -> None:
    lib = _mutate_case(_make_input(tmp_path), case, tmp_path)
    with pytest.raises((RuntimeError, ValueError)):
        package.validate_library_input(lib)


def test_validate_library_input_clean_and_errors_name_offender(tmp_path: Path) -> None:
    lib = _make_input(tmp_path)
    plan = package.validate_library_input(lib)
    assert plan.source_dir == lib
    assert plan.protocol_paths == ("proto_alpha.json", "proto_beta.json")
    assert plan.program_paths == ("prog_proto_alpha.json", "prog_proto_beta.json")
    assert plan.protocol_count == 2 and plan.program_count == 2
    assert plan.expected_files == frozenset(
        {
            "manifest.json",
            "programs_manifest.json",
            "proto_alpha.json",
            "proto_beta.json",
            "prog_proto_alpha.json",
            "prog_proto_beta.json",
        }
    )
    assert plan.staged_target == "protobench/resources/library"
    (lib / "extra.txt").write_text("stray", encoding="utf-8")
    with pytest.raises(ValueError, match="extra.txt"):
        package.validate_library_input(lib)


def test_stage_library_input_copies_exact_bytes(tmp_path: Path) -> None:
    lib = _make_input(tmp_path)
    plan = package.validate_library_input(lib)
    stage_dir, dest = package.stage_library_input(plan, tmp_path / "stage" / "library")
    assert dest == "protobench/resources/library"
    assert {p.name for p in stage_dir.iterdir()} == plan.expected_files
    for name in plan.expected_files:
        assert (stage_dir / name).read_bytes() == (lib / name).read_bytes()
    with pytest.raises(ValueError, match="not empty"):
        package.stage_library_input(plan, stage_dir)
    fresh = tmp_path / "stage2"
    fresh.mkdir()
    (fresh / "unused.txt").write_text("occupied", encoding="utf-8")
    with pytest.raises(ValueError):
        package.stage_library_input(plan, fresh)
    fresh2 = tmp_path / "stage3"
    fresh2.write_bytes(b"not a dir")
    with pytest.raises(ValueError):
        package.stage_library_input(plan, fresh2)
    (lib / "proto_alpha.json").unlink()
    with pytest.raises(RuntimeError, match="vanished"):
        package.stage_library_input(plan, tmp_path / "stage4")


@needs_symlinks
def test_reject_symlinked_stage(tmp_path: Path) -> None:
    plan = package.validate_library_input(_make_input(tmp_path))
    stage_dir, _ = package.stage_library_input(plan, tmp_path / "stage" / "library")
    link = tmp_path / "stage_link"
    link.symlink_to(stage_dir, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        package.stage_library_input(plan, link)


def _stage_into_internal(
    bundle: Path, plan: package.LibraryBundlePlan, internal_rel: str = "_internal"
) -> Path:
    lib_dir = bundle / internal_rel / "protobench" / "resources" / "library"
    package.stage_library_input(plan, lib_dir)
    return lib_dir


def test_verify_built_client(tmp_path: Path) -> None:
    plan = package.validate_library_input(_make_input(tmp_path))
    bundle = tmp_path / "client-build"
    package.verify_built_library(bundle, edition="client")
    package.verify_built_library(bundle, plan, edition="client")
    lib_dir = bundle / "_internal" / "protobench" / "resources" / "library"
    lib_dir.mkdir(parents=True)
    package.verify_built_library(bundle, None, edition="client")
    (lib_dir / "manifest.json").write_text("{}", encoding="utf-8")
    with pytest.raises(RuntimeError, match="manifest"):
        package.verify_built_library(bundle, None, edition="client")
    (lib_dir / "manifest.json").unlink()
    nested = lib_dir / "nested"
    nested.mkdir()
    (nested / "programs_manifest.json").write_text("{}", encoding="utf-8")
    with pytest.raises(RuntimeError, match="programs_manifest.json"):
        package.verify_built_library(bundle, None, edition="client")
    (nested / "programs_manifest.json").unlink()
    nested.rmdir()
    lib_dir.rmdir()
    with pytest.raises(ValueError, match="unknown edition"):
        package.verify_built_library(bundle, None, edition="weird")
    with pytest.raises(ValueError, match="plan is required"):
        package.verify_built_library(bundle, None, edition="extended")


@pytest.mark.parametrize(
    "internal_rel",
    ["_internal", "ProtoBench.app/Contents/Frameworks", "Contents/MacOS"],
)
def test_verify_built_extended_ok(tmp_path: Path, internal_rel: str) -> None:
    plan = package.validate_library_input(_make_input(tmp_path))
    bundle = tmp_path / "extended-build"
    _stage_into_internal(bundle, plan, internal_rel)
    package.verify_built_library(bundle, plan, edition="extended")
    if internal_rel == "_internal":
        package.verify_built_library(
            bundle,
            plan,
            edition="extended",
            internal_root=bundle / internal_rel,
        )


def test_verify_built_extended_mismatches(tmp_path: Path) -> None:
    lib = _make_input(tmp_path)
    plan = package.validate_library_input(lib)

    def fresh_bundle(name: str) -> Path:
        bundle = tmp_path / name
        _stage_into_internal(bundle, plan)
        return bundle

    missing_dir = tmp_path / "no-lib"
    missing_dir.mkdir()
    with pytest.raises(RuntimeError, match="missing"):
        package.verify_built_library(missing_dir, plan, edition="extended")

    removed = fresh_bundle("removed")
    (removed / "_internal/protobench/resources/library/proto_alpha.json").unlink()
    with pytest.raises(RuntimeError, match="missing="):
        package.verify_built_library(removed, plan, edition="extended")

    extra = fresh_bundle("extra")
    (extra / "_internal/protobench/resources/library/extra.txt").write_bytes(b"x")
    with pytest.raises(RuntimeError, match="extra="):
        package.verify_built_library(extra, plan, edition="extended")

    subdir = fresh_bundle("subdir")
    (subdir / "_internal/protobench/resources/library/sub").mkdir()
    with pytest.raises(RuntimeError, match="non-file"):
        package.verify_built_library(subdir, plan, edition="extended")

    modified = fresh_bundle("modified")
    mod_file = modified / "_internal/protobench/resources/library/proto_alpha.json"
    mod_file.write_bytes(mod_file.read_bytes() + b" ")
    with pytest.raises(RuntimeError, match="bytes differ"):
        package.verify_built_library(modified, plan, edition="extended")

    pretty_manifest = fresh_bundle("pretty_manifest")
    mpath = pretty_manifest / "_internal/protobench/resources/library/manifest.json"
    data = json.loads(mpath.read_text(encoding="utf-8"))
    mpath.write_text(json.dumps(data, indent=2), encoding="utf-8")
    with pytest.raises(RuntimeError, match="manifest.json"):
        package.verify_built_library(pretty_manifest, plan, edition="extended")

    pretty_programs = fresh_bundle("pretty_programs")
    ppath = pretty_programs / "_internal/protobench/resources/library/programs_manifest.json"
    pdata = json.loads(ppath.read_text(encoding="utf-8"))
    ppath.write_text(json.dumps(pdata, indent=2), encoding="utf-8")
    with pytest.raises(RuntimeError, match="programs_manifest.json"):
        package.verify_built_library(pretty_programs, plan, edition="extended")


@needs_symlinks
def test_reject_symlinks_in_built_libraries(tmp_path: Path) -> None:
    lib = _make_input(tmp_path)
    plan = package.validate_library_input(lib)
    client = tmp_path / "client"
    lib_dir = client / "_internal/protobench/resources/library"
    lib_dir.parent.mkdir(parents=True)
    lib_dir.symlink_to(tmp_path / "nowhere", target_is_directory=True)
    with pytest.raises(RuntimeError, match="symlink"):
        package.verify_built_library(client, None, edition="client")

    bundle = tmp_path / "extended"
    real_lib = _stage_into_internal(bundle, plan)
    sym_file = real_lib / "proto_alpha.json"
    sym_file.unlink()
    sym_file.symlink_to(lib / "proto_alpha.json")
    with pytest.raises(RuntimeError, match="non-file"):
        package.verify_built_library(bundle, plan, edition="extended")

    sym_file.unlink()
    shutil.copy2(lib / "proto_alpha.json", sym_file)
    moved_lib = real_lib.rename(tmp_path / "moved-lib")
    real_lib.symlink_to(moved_lib, target_is_directory=True)
    with pytest.raises(RuntimeError, match="missing"):
        package.verify_built_library(bundle, plan, edition="extended")


@pytest.mark.parametrize("platform", ["linux", "win32", "darwin"])
def test_pyinstaller_cmd_default_and_extra_data(
    monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    entry = Path("/tmp/work/protobench_entry.py")
    base = package._pyinstaller_cmd(entry)
    assert base == package._pyinstaller_cmd(entry, ())
    assert base.count("--add-data") == 1
    assert base[-1] == str(entry)
    assert ("--windowed" in base) is (platform in ("win32", "darwin"))
    src = Path("/tmp/staged-library")
    alt_work = Path("/tmp/alt-work")
    extra = package._pyinstaller_cmd(entry, [(src, "protobench/resources/library")], work=alt_work)
    sep = ";" if platform == "win32" else ":"
    flags = [i for i, part in enumerate(extra) if part == "--add-data"]
    assert len(flags) == 2
    assert flags[0] < flags[1]
    assert extra[flags[1] + 1] == f"{src}{sep}protobench/resources/library"
    assert extra[extra.index("--distpath") + 1] == str(alt_work / "dist")


def test_pyinstaller_with_release_and_work_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "default-work"
    release = tmp_path / "default-release"
    monkeypatch.setattr(package, "WORK", work)
    monkeypatch.setattr(package, "RELEASE", release)
    monkeypatch.setattr(sys, "platform", "win32")
    commands: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd == ["git", "rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{0:040x}\n")
        commands.append(cmd)
        distpath = Path(cmd[cmd.index("--distpath") + 1])
        built = distpath / package.NAME
        built.mkdir(parents=True, exist_ok=True)
        (built / package.NAME).write_bytes(b"exe")
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    target = package.Target("1.2.3.4", "6.22.3", "3.12", "windows", "x86_64", suffix="-extended")
    assert target.folder.endswith("-extended")
    stage = tmp_path / "stage"
    stage.mkdir()
    custom_release = tmp_path / "custom-release"
    custom_work = tmp_path / "custom-work"
    folder = package.pyinstaller(
        target,
        extra_data=[(stage, package.LIBRARY_DEST)],
        release_root=custom_release,
        work_root=custom_work,
    )
    assert folder.parent == custom_release and folder.name == target.folder
    assert folder.joinpath(package.NAME).is_file()
    assert commands[0][commands[0].index("--distpath") + 1] == str(custom_work / "dist")
    assert f"{stage};{package.LIBRARY_DEST}" in commands[0]
    assert package.RELEASE == release and package.WORK == work
    default_target = package.Target("1.2.3.4", "6.22.3", "3.12", "windows", "x86_64")
    default_folder = package.pyinstaller(default_target)
    assert default_folder.parent == release and default_folder.name.endswith("x86_64")
    default_cmd = package._pyinstaller_cmd(
        custom_work / "protobench_entry.py", (), work=custom_work
    )
    assert default_cmd.count("--add-data") == 1


def test_appimage_and_runtime_sources_custom_release_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(package, "WORK", tmp_path / "work")
    monkeypatch.setattr(package, "RELEASE", tmp_path / "release")
    monkeypatch.setattr(package, "BUILD", tmp_path / "build")
    monkeypatch.setattr(package, "TOOLS", tmp_path / "tools")
    monkeypatch.setattr(package, "appimagetool", lambda: tmp_path / "appimagetool")
    monkeypatch.setattr(package, "appimage_runtime", lambda: tmp_path / "runtime")
    monkeypatch.setattr(package, "install_appimage_icons", lambda _appdir: None)
    monkeypatch.setattr(package, "_runtime_checkout", lambda: tmp_path / "repo")

    def fake_download(_url: str, target: Path, _sha: str) -> Path:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"payload")
        return target

    monkeypatch.setattr(package, "_download", fake_download)
    staged_dirs: list[Path] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> None:
        for arg in cmd:
            if arg.startswith("--output="):
                Path(arg.partition("=")[2]).write_bytes(b"tar-bytes")
        if cmd and cmd[0] == str(tmp_path / "appimagetool"):
            staged_dirs.append(Path(cmd[-2]))
            Path(cmd[-1]).write_bytes(b"image-bytes")

    monkeypatch.setattr(subprocess, "run", fake_run)
    target = package.Target("1.2.3.4", "6.22.3", "3.12", "linux", "x86_64", suffix="-extended")
    folder = tmp_path / target.folder
    folder.mkdir()
    (folder / package.NAME).write_bytes(b"bin")
    out_root = tmp_path / "ext-release"
    image = package.appimage(folder, target, release_root=out_root)
    assert image.parent == out_root and image.is_file()
    assert staged_dirs[-1] == tmp_path / "work" / "AppDir"
    custom_work = tmp_path / "ext-work"
    isolated_image = package.appimage(folder, target, release_root=out_root, work_root=custom_work)
    assert isolated_image.is_file()
    assert staged_dirs[-1] == custom_work / "AppDir"
    default_target = package.Target("1.2.3.4", "6.22.3", "3.12", "linux", "x86_64")
    default_image = package.appimage(folder, default_target)
    assert default_image.parent == tmp_path / "release"
    assert staged_dirs[-1] == tmp_path / "work" / "AppDir"
    sources = package.runtime_sources(target, release_root=out_root)
    assert sources.parent == out_root and sources.is_file()
    assert sources.name.endswith("-sources-extended.tar.xz")
    default_sources = package.runtime_sources(default_target)
    assert default_sources.name.endswith("-sources.tar.xz")
    assert not default_sources.name.endswith("-extended.tar.xz")


class DeployStubs:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
        self.tmp_path = tmp_path
        self.target = package.Target("1.2.3.4", "6.22.3", "3.12", platform, "x86_64")
        self.pyinstaller_calls: list[tuple[package.Target, dict[str, Any]]] = []
        self.checked: list[Path] = []
        self.packaged_roots: list[Path | None] = []
        self.appimage_work_roots: list[Path | None] = []
        self.smoke_commands: list[list[str]] = []
        self.reports: list[list[Path]] = []
        monkeypatch.setattr(sys, "platform", platform)
        monkeypatch.setattr(package, "current_target", lambda: self.target)
        monkeypatch.setattr(package, "pyinstaller", self.pyinstaller)
        monkeypatch.setattr(package, "check_build", self.check_build)
        monkeypatch.setattr(package, "check_start", lambda command: "CHECK-START OK")
        monkeypatch.setattr(package, "appimage", self.appimage)
        monkeypatch.setattr(package, "runtime_sources", self.runtime_sources)
        monkeypatch.setattr(package, "zip_folder", self.zip_folder)
        monkeypatch.setattr(package, "report", self.report)
        monkeypatch.setattr(frozen_serial_smoke, "run", self.serial_smoke)
        monkeypatch.setattr(deploy, "check_appimage", lambda image: "CHECK-START OK")

    def pyinstaller(
        self,
        target: package.Target,
        *,
        extra_data: Any = (),
        release_root: Path | None = None,
        work_root: Path | None = None,
    ) -> Path:
        self.pyinstaller_calls.append(
            (
                target,
                {
                    "extra_data": list(extra_data),
                    "release_root": release_root,
                    "work_root": work_root,
                },
            )
        )
        out = (release_root or self.tmp_path / "out") / target.folder
        internal = out / "_internal"
        internal.mkdir(parents=True, exist_ok=True)
        (internal / "keep.txt").write_text("x", encoding="utf-8")
        for src, dest in extra_data:
            shutil.copytree(src, out / "_internal" / dest, dirs_exist_ok=True)
        return out

    def check_build(self, folder: Path) -> list[str]:
        self.checked.append(folder)
        return []

    def serial_smoke(self, command: list[str]) -> tuple[object, ...]:
        self.smoke_commands.append(command)
        return ()

    def appimage(
        self,
        folder: Path,
        target: package.Target,
        *,
        release_root: Path | None = None,
        work_root: Path | None = None,
    ) -> Path:
        self.packaged_roots.append(release_root)
        self.appimage_work_roots.append(work_root)
        image = (release_root or self.tmp_path / "out") / f"{target.folder}.AppImage"
        image.write_bytes(b"appimage")
        return image

    def runtime_sources(self, target: package.Target, *, release_root: Path | None = None) -> Path:
        self.packaged_roots.append(release_root)
        src = (release_root or self.tmp_path / "out") / "sources.tar.xz"
        src.write_bytes(b"src")
        return src

    def zip_folder(self, folder: Path) -> Path:
        z = folder.parent / f"{folder.name}.zip"
        z.write_bytes(b"zip")
        return z

    def report(self, folder: Path, packages: list[Path]) -> None:
        self.reports.append(list(packages))


def test_deploy_pyinstaller_client_flow_and_leak_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stubs = DeployStubs(tmp_path, monkeypatch, "linux")
    assert deploy.main(["--builder", "pyinstaller"]) == 0
    assert stubs.pyinstaller_calls[0] == (
        stubs.target,
        {"extra_data": [], "release_root": None, "work_root": None},
    )
    assert stubs.checked == [tmp_path / "out" / stubs.target.folder]
    assert len(stubs.reports) == 1
    stubs.checked.clear()
    stubs.reports.clear()

    def leaking_pyinstaller(target: package.Target) -> Path:
        folder = stubs.pyinstaller(target)
        leak = folder / "_internal" / "protobench" / "resources" / "library"
        leak.mkdir(parents=True, exist_ok=True)
        (leak / "manifest.json").write_text("{}", encoding="utf-8")
        return folder

    monkeypatch.setattr(package, "pyinstaller", leaking_pyinstaller)
    with pytest.raises(RuntimeError, match="manifest"):
        deploy.build_client(builder="pyinstaller")
    assert stubs.checked == [] and stubs.reports == []


def test_deploy_client_leak_on_explicit_no_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stubs = DeployStubs(tmp_path, monkeypatch, "linux")

    def leaking_pyinstaller(target: package.Target) -> Path:
        folder = stubs.pyinstaller(target)
        leak = folder / "_internal" / "protobench" / "resources" / "library"
        leak.mkdir(parents=True, exist_ok=True)
        (leak / "programs_manifest.json").write_text("{}", encoding="utf-8")
        return folder

    monkeypatch.setattr(package, "pyinstaller", leaking_pyinstaller)
    with pytest.raises(RuntimeError):
        deploy.build_client(builder="pyinstaller", no_package=True)
    leak_file = (
        stubs.pyinstaller(stubs.target)
        / "_internal/protobench/resources/library/programs_manifest.json"
    )
    leak_file.unlink()
    monkeypatch.setattr(package, "pyinstaller", stubs.pyinstaller)
    assert deploy.main(["--builder", "pyinstaller", "--edition", "client", "--no-package"]) == 0


def test_deploy_extended_cli_and_programmatic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = _make_input(tmp_path)
    stubs = DeployStubs(tmp_path, monkeypatch, "linux")
    original_pyinstaller = stubs.pyinstaller
    staged_paths: list[Path] = []

    def capturing_pyinstaller(target: package.Target, **kwargs: Any) -> Path:
        for src, _dest in kwargs.get("extra_data", ()):
            staged_paths.append(src)
        return original_pyinstaller(target, **kwargs)

    monkeypatch.setattr(package, "pyinstaller", capturing_pyinstaller)
    assert (
        deploy.main(
            [
                "--builder",
                "pyinstaller",
                "--edition",
                "extended",
                "--library-input",
                str(lib),
                "--no-package",
            ]
        )
        == 0
    )
    target, call = stubs.pyinstaller_calls[-1]
    assert target.suffix == "-extended" and target.folder.endswith("-extended")
    assert call["release_root"] is None and call["work_root"] is not None
    assert len(staged_paths) == 1 and not staged_paths[0].exists()
    assert stubs.reports == [[]]

    custom_root = tmp_path / "custom-ext-release"
    assert (
        deploy.build_edition(
            builder="pyinstaller", edition="extended", library_input=lib, release_root=custom_root
        )
        == 0
    )
    assert stubs.pyinstaller_calls[-1][1]["release_root"] == custom_root
    assert stubs.packaged_roots == [custom_root, custom_root]
    assert stubs.appimage_work_roots == [package.WORK.parent / "pyinstaller-extended"]
    assert stubs.reports[-1][0].parent == custom_root

    win_stubs = DeployStubs(tmp_path / "win", monkeypatch, "win32")
    win_client_root = tmp_path / "win-client-release"
    assert (
        deploy.build_client(builder="pyinstaller", release_root=win_client_root, no_package=True)
        == 0
    )
    assert win_stubs.pyinstaller_calls[-1][1]["release_root"] == win_client_root
    assert deploy.build_client(builder="pyinstaller", release_root=win_client_root) == 0
    assert win_stubs.reports[-1][0].suffix == ".zip"
    assert deploy.build_client(builder="pyinstaller") == 0

    with pytest.raises(ValueError, match="--library-input"):
        deploy.build_edition(edition="extended")
    with pytest.raises(ValueError, match="library_input"):
        deploy.build_edition(edition="client", library_input=lib)
    with pytest.raises(ValueError, match="unknown edition"):
        deploy.build_edition(edition="other", no_package=True)


def test_deploy_extended_post_build_failure_stops_before_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = _make_input(tmp_path)
    stubs = DeployStubs(tmp_path, monkeypatch, "linux")

    def broken_pyinstaller(target: package.Target, **kwargs: Any) -> Path:
        folder = stubs.pyinstaller(target, **kwargs)
        lib_out = folder / "_internal" / "protobench" / "resources" / "library"
        shutil.rmtree(lib_out, ignore_errors=True)
        lib_out.mkdir(parents=True)
        return folder

    monkeypatch.setattr(package, "pyinstaller", broken_pyinstaller)
    with pytest.raises(RuntimeError):
        deploy.build_edition(builder="pyinstaller", edition="extended", library_input=lib)
    assert stubs.checked == [] and stubs.reports == []


def test_internal_root_and_staging_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = tmp_path / "app-dir"
    macos = bundle / "Contents" / "MacOS"
    macos.mkdir(parents=True)
    assert package._bundle_internal_dir(bundle, None) == macos
    explicit = tmp_path / "explicit"
    assert package._bundle_internal_dir(bundle, explicit) == explicit
    empty = tmp_path / "empty-bundle"
    assert package._bundle_internal_dir(empty, None) == empty / "_internal"

    lib = _make_input(tmp_path)
    plan = package.validate_library_input(lib)
    lib_out = tmp_path / "reader-fail" / "_internal/protobench/resources/library"
    package.stage_library_input(plan, lib_out)

    def wrong_entries(self: EditorFiles) -> tuple[Any, ...]:
        return ()

    monkeypatch.setattr(EditorFiles, "entries", wrong_entries)
    with pytest.raises(RuntimeError, match="do not match"):
        package.verify_built_library(tmp_path / "reader-fail", plan, edition="extended")

    def boom(self: EditorFiles, entry: Any) -> Any:
        raise ValueError("reader boom")

    monkeypatch.undo()
    monkeypatch.setattr(EditorFiles, "read_entry", boom)
    with pytest.raises(RuntimeError, match="failed reader checks"):
        package.verify_built_library(tmp_path / "reader-fail", plan, edition="extended")


def test_additional_branch_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lib = _make_input(tmp_path)
    manifest_path = lib / "manifest.json"
    original_manifest = manifest_path.read_bytes()
    data = json.loads(original_manifest.decode("utf-8"))
    data["entries"][0]["path"] = "sub/missing.json"
    manifest_path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="flat filename"):
        package.validate_library_input(lib)
    manifest_path.write_bytes(original_manifest)

    from types import SimpleNamespace

    from protobench.domain.model import experiment_preflight
    from protobench.domain.validation import Level

    fake_issue = SimpleNamespace(code="experiment.fake", path="roles[meter]", level=Level.ERROR)
    monkeypatch.setattr(experiment_preflight, "preflight", lambda *a, **k: [fake_issue])
    with pytest.raises(ValueError, match="failed preflight"):
        package.validate_library_input(lib)


def test_pyinstaller_linux_prune_and_overwrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(package, "WORK", tmp_path / "work")
    monkeypatch.setattr(package, "RELEASE", tmp_path / "release")
    monkeypatch.setattr(package, "prune_linux", lambda folder: ["libdrop.so"])

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd == ["git", "rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="abc\n")
        distpath = Path(cmd[cmd.index("--distpath") + 1])
        built = distpath / package.NAME
        built.mkdir(parents=True, exist_ok=True)
        (built / package.NAME).write_bytes(b"exe")
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    target = package.Target("1.2.3.4", "6.22.3", "3.12", "linux", "x86_64")
    first = package.pyinstaller(target)
    assert first.is_dir()
    second = package.pyinstaller(target)
    assert second == first and second.joinpath(package.NAME).is_file()


def test_deploy_macos_packaging_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stubs = DeployStubs(tmp_path, monkeypatch, "darwin")
    assert deploy.main(["--builder", "pyinstaller"]) == 0
    assert stubs.reports[-1][0].suffix == ".zip"


def test_deploy_relative_release_root_and_library_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_input(tmp_path)
    monkeypatch.chdir(tmp_path)
    stubs = DeployStubs(tmp_path, monkeypatch, "linux")
    original_pyinstaller = stubs.pyinstaller

    def creating_pyinstaller(target: package.Target, **kwargs: Any) -> Path:
        folder = original_pyinstaller(target, **kwargs)
        (folder / package.exe_name()).write_bytes(b"exe")
        return folder

    monkeypatch.setattr(package, "pyinstaller", creating_pyinstaller)
    assert (
        deploy.build_edition(
            builder="pyinstaller",
            edition="extended",
            library_input=Path("libinput"),
            release_root=Path("rel_out"),
        )
        == 0
    )
    built_target, call = stubs.pyinstaller_calls[-1]
    expected_root = (tmp_path / "rel_out").resolve()
    expected_folder = expected_root / built_target.folder
    assert call["release_root"] == expected_root and expected_root.is_absolute()
    assert (
        stubs.pyinstaller_calls[-1][1]["work_root"] == package.WORK.parent / "pyinstaller-extended"
    )
    assert stubs.appimage_work_roots == [package.WORK.parent / "pyinstaller-extended"]
    assert len(stubs.smoke_commands) == 1
    program = Path(stubs.smoke_commands[0][0])
    assert program.is_absolute() and program.is_file()
    assert program == expected_folder / package.exe_name()

    stubs.smoke_commands.clear()
    assert (
        deploy._check_and_pack(
            Path("rel_out") / built_target.folder,
            built_target,
            no_package=True,
            release_root=None,
        )
        == 0
    )
    assert stubs.smoke_commands[0][0] == str(program)


@pytest.mark.parametrize(
    "case",
    ["missing_library", "extra_file", "bad_digest", "client_with_library", "runtime_error"],
)
def test_deploy_main_refusals_clean_stderr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: str,
) -> None:
    lib = _make_input(tmp_path)
    stubs = DeployStubs(tmp_path, monkeypatch, "linux")
    out_root = tmp_path / "refused-out"
    match_text = ""
    if case == "missing_library":
        argv = ["--edition", "extended"]
        match_text = "--library-input"
    elif case == "extra_file":
        (lib / "vectors.json").write_text("{}", encoding="utf-8")
        argv = [
            "--edition",
            "extended",
            "--library-input",
            str(lib),
            "--release-root",
            str(out_root),
        ]
        match_text = "vectors.json"
    elif case == "bad_digest":
        program_file = lib / "prog_proto_alpha.json"
        program_file.write_bytes(program_file.read_bytes() + b" ")
        argv = [
            "--edition",
            "extended",
            "--library-input",
            str(lib),
            "--release-root",
            str(out_root),
        ]
    elif case == "client_with_library":
        argv = ["--edition", "client", "--library-input", str(lib)]
        match_text = "library_input"
    else:

        def fail_validation(path: Path) -> Any:
            raise RuntimeError("synthetic validation refusal")

        monkeypatch.setattr(package, "validate_library_input", fail_validation)
        argv = [
            "--edition",
            "extended",
            "--library-input",
            str(lib),
            "--release-root",
            str(out_root),
        ]
        match_text = "synthetic validation refusal"

    rc = deploy.main(["--builder", "pyinstaller", *argv])
    err = capsys.readouterr().err
    assert rc != 0
    assert "Traceback" not in err
    assert len(err.strip().splitlines()) == 1
    assert err.startswith("error: ") and len(err.strip()) > len("error:")
    if match_text:
        assert match_text in err
    assert stubs.pyinstaller_calls == [] and stubs.reports == []
    assert not out_root.exists()
