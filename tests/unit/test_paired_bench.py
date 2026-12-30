"""Paired base/current startup benchmarking keeps code regression separate from host drift."""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any

import pytest

import ci
from buildtools import bench, bench_workspace

pytestmark = pytest.mark.unit

BASE_SHA = "0123456789abcdef0123456789abcdef01234567"
CURRENT_SHA = "89abcdef0123456789abcdef0123456789abcdef"


def sample(paint: float, over: float, ref: float = 100.0) -> bench.Sample:
    return bench.Sample("t", paint, ref + over, ref)


def paired(
    base: bench.Sample,
    current: bench.Sample,
    *,
    control: bool = False,
    attempt: int = 1,
) -> bench.PairedSample:
    return bench.PairedSample(
        base, current, CURRENT_SHA if control else BASE_SHA, CURRENT_SHA, control, attempt
    )


def completed(cmd: list[str], stdout: Any = "", code: int = 0) -> subprocess.CompletedProcess[Any]:
    return subprocess.CompletedProcess(cmd, code, stdout)


def test_explicit_base_revision_is_resolved_locally(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return completed(cmd, BASE_SHA + "\n")

    monkeypatch.setattr(subprocess, "run", run)
    assert bench.resolve_base_revision("topic") == BASE_SHA
    assert calls == [["git", "rev-parse", "--verify", "--quiet", "topic^{commit}"]]


def test_feature_and_detached_bases_use_merge_base_with_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if cmd[:2] == ["git", "branch"]:
            return completed(cmd, "\n")
        if any("origin/master" in part for part in cmd):
            return completed(cmd, code=1)
        if cmd[:2] == ["git", "rev-parse"]:
            return completed(cmd, BASE_SHA + "\n")
        if cmd[:2] == ["git", "merge-base"]:
            assert cmd[3] == "master"
            return completed(cmd, BASE_SHA + "\n")
        raise AssertionError(cmd)

    monkeypatch.setattr(subprocess, "run", run)
    assert bench.resolve_base_revision() == BASE_SHA
    assert not any("fetch" in part for cmd in calls for part in cmd)


def test_master_uses_first_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["git", "branch"]:
            return completed(cmd, "master\n")
        assert cmd == ["git", "rev-parse", "--verify", "--quiet", "HEAD^^{commit}"]
        return completed(cmd, BASE_SHA + "\n")

    monkeypatch.setattr(subprocess, "run", run)
    assert bench.resolve_base_revision() == BASE_SHA


def test_master_without_first_parent_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["git", "branch"]:
            return completed(cmd, "master\n")
        assert cmd == ["git", "rev-parse", "--verify", "--quiet", "HEAD^^{commit}"]
        return completed(cmd, code=1)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(bench.BaseUnavailable, match="HEAD"):
        bench.resolve_base_revision()


def test_explicit_head_has_intentional_current_control(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        bench,
        "_revision",
        lambda rev, *, required=True: CURRENT_SHA,
    )
    assert bench.resolve_base_revision("HEAD") == CURRENT_SHA
    monkeypatch.setattr(
        bench, "measure_paired", lambda *_args, **_kwargs: (sample(100, 200), sample(100, 200))
    )
    assert bench.paired_attempt(Path("base"), CURRENT_SHA, CURRENT_SHA, 1).control is True


def test_equal_merge_base_has_intentional_current_control(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["git", "branch"]:
            return completed(cmd, "\n")
        if any("origin/master" in part for part in cmd):
            return completed(cmd, code=1)
        if cmd[:2] == ["git", "rev-parse"]:
            return completed(cmd, CURRENT_SHA + "\n")
        if cmd[:2] == ["git", "merge-base"]:
            return completed(cmd, CURRENT_SHA + "\n")
        raise AssertionError(cmd)

    monkeypatch.setattr(subprocess, "run", run)
    base = bench.resolve_base_revision()
    assert base == CURRENT_SHA
    monkeypatch.setattr(
        bench, "measure_paired", lambda *_args, **_kwargs: (sample(100, 200), sample(100, 200))
    )
    assert bench.paired_attempt(Path("base"), base, CURRENT_SHA, 1).control is True


def test_missing_base_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["git", "branch"]:
            return completed(cmd, "feature\n")
        return completed(cmd, code=1)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(bench.BaseUnavailable, match="local commit"):
        bench.resolve_base_revision()


def archive_bytes(files: dict[str, bytes]) -> bytes:
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return output.getvalue()


def write_locks(root: Path, *, pyproject: bytes = b"project", lock: bytes = b"lock") -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_bytes(pyproject)
    (root / "uv.lock").write_bytes(lock)
    (root / "src/protobench").mkdir(parents=True)
    (root / "src/protobench/__init__.py").touch()


def test_archive_materializes_offline_and_isolates_imports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = tmp_path / "current"
    write_locks(current)
    commands: list[list[str]] = []
    real_run = subprocess.run

    def run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[object]:
        commands.append(cmd)
        if cmd[:2] == ["git", "archive"]:
            files = {
                "pyproject.toml": b"project",
                "uv.lock": b"lock",
                "src/protobench/__init__.py": b"",
            }
            return completed(cmd, archive_bytes(files))
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(bench, "ROOT", current)
    monkeypatch.setattr(bench, "HISTORY_DIR", tmp_path / "history")
    monkeypatch.setattr(subprocess, "run", run)
    with bench.materialize_base(BASE_SHA) as base:
        _wall, out = bench._timed(
            [sys.executable, "-c", "import protobench; print(protobench.__file__)"], base
        )
        assert f"{base / 'src' / 'protobench' / '__init__.py'}" in out
        assert base.parent == tmp_path / "history"
    assert not any(
        forbidden in part
        for cmd in commands
        for part in cmd
        for forbidden in ("fetch", "checkout", "worktree")
    )


LIBRARIES = ("core", "frames", "transports", "observation", "storage", "engine", "ui")


@pytest.mark.parametrize("count", [0, 2, 3, 4, 5, 6, 7])
def test_each_revision_uses_only_its_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    root = tmp_path / "revision"
    installed = tmp_path / "installed"
    for index, name in enumerate(LIBRARIES):
        sibling = installed / f"protobench_{name}"
        sibling.mkdir(parents=True)
        (sibling / "__init__.py").write_text("origin = 'installed'", "utf-8")
        if index < count:
            package = root / "packages" / name / "src" / sibling.name
            package.mkdir(parents=True)
            (package / "__init__.py").write_text("origin = 'revision'", "utf-8")
    app = root / "src/protobench"
    app.mkdir(parents=True)
    (app / "__init__.py").touch()
    monkeypatch.setenv("PYTHONPATH", str(installed))
    # Simulate a site-packages entry even when the subprocess replaces PYTHONPATH.
    probe = f"""
import sys
sys.path.append({str(installed)!r})
for package in {tuple("protobench_" + name for name in LIBRARIES)!r}:
    try:
        print(__import__(package).origin)
    except ModuleNotFoundError:
        print("absent")
"""
    _, output = bench._timed([sys.executable, "-c", probe], root)
    assert output.splitlines() == ["revision"] * count + ["absent"] * (len(LIBRARIES) - count)


def revision_files(*, split: bool, marker: str = "current") -> dict[str, bytes]:
    """A minimal dependency graph with a third-party runtime and a dev extra."""
    project = """
[project]
name = "protobench"
requires-python = ">=3.12,<3.14"
dependencies = ["example==1"]
[project.optional-dependencies]
dev = ["tool==1"]
[tool.uv]
environments = ["sys_platform == 'linux'"]
[tool.coverage.run]
source = ["protobench"]
branch = true
"""
    lock = """
version = 1
[[package]]
name = "protobench"
source = { editable = "." }
dependencies = [{name = "example"}]
[package.metadata]
requires-dist = [{name = "example", specifier = "==1"}]
[[package]]
name = "example"
version = "1"
wheels = [{url = "example.whl", hash = "sha256:abc"}]
"""
    files = {"src/protobench/__init__.py": f"origin = '{marker}'".encode()}
    if split:
        project = project.replace(
            '["example==1"]',
            '["protobench-core==0.1.0.0.dev0","protobench-frames==0.1.0.0.dev0","example==1"]',
        ).replace('["protobench"]', '["protobench", "protobench_core", "protobench_frames"]')
        project += """
[tool.uv.workspace]
members = ["packages/core", "packages/frames"]
[tool.uv.sources]
protobench-core = { workspace = true }
protobench-frames = { workspace = true }
"""
        lock = (
            lock.replace(
                "version = 1",
                "version = 1\n[manifest]\n"
                'members = ["protobench","protobench-core","protobench-frames"]',
            )
            .replace(
                '{name = "example"}]',
                '{name = "example"}, {name = "protobench-core"}, {name = "protobench-frames"}]',
            )
            .replace(
                'specifier = "==1"}]',
                'specifier = "==1"}, {name = "protobench-core", editable = "packages/core"},'
                '{name = "protobench-frames", editable = "packages/frames"}]',
            )
        )
        for name in ("core", "frames"):
            lock += f"""
[[package]]
name = "protobench-{name}"
version = "0.1.0.0.dev0"
source = {{ editable = "packages/{name}" }}
"""
            deps = '["protobench-core==0.1.0.0.dev0"]' if name == "frames" else "[]"
            files[f"packages/{name}/pyproject.toml"] = f"""
[build-system]
requires = ["setuptools>=77"]
build-backend = "setuptools.build_meta"
[project]
name = "protobench-{name}"
version = "0.1.0.0.dev0"
requires-python = ">=3.12,<3.14"
dependencies = {deps}
""".encode()
            path = f"packages/{name}/src/protobench_{name}/__init__.py"
            files[path] = f"origin = '{marker}'".encode()
        lock += """
dependencies = [{name = "protobench-core"}]
[package.metadata]
requires-dist = [{name = "protobench-core", editable = "packages/core"}]
"""
    files["pyproject.toml"] = project.encode()
    files["uv.lock"] = lock.encode()
    return files


def prepare_pair(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    current: dict[str, bytes],
    *,
    split_base: bool,
) -> None:
    root = tmp_path / "current"
    for path, data in current.items():
        (root / path).parent.mkdir(exist_ok=True, parents=True)
        (root / path).write_bytes(data)
    archive = archive_bytes(revision_files(split=split_base, marker="base"))
    real_run = subprocess.run

    def run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        if cmd[:2] == ["git", "archive"]:
            return completed(cmd, archive)
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(bench, "ROOT", root)
    monkeypatch.setattr(bench, "HISTORY_DIR", tmp_path / "history")
    monkeypatch.setattr(subprocess, "run", run)


@pytest.mark.parametrize("split", [False, True])
@pytest.mark.parametrize("change", [b"", b"# changed", b"\r"])
def test_matching_layouts_allow_only_checkout_line_endings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, split: bool, change: bytes
) -> None:
    current = revision_files(split=split)
    for path, data in current.items():
        if path.endswith(("pyproject.toml", "uv.lock")):
            current[path] = data.replace(b"\n", b"\r\n")
    current["uv.lock"] += change
    prepare_pair(tmp_path, monkeypatch, current, split_base=split)
    if change:
        with pytest.raises(bench.BaseUnavailable, match="dependency lock differs"):
            with bench.materialize_base(BASE_SHA):
                pass
    else:
        with bench.materialize_base(BASE_SHA) as base:
            assert (base / "uv.lock").is_file()


@pytest.mark.parametrize("split_base", [True, False])
def test_archive_and_current_import_their_own_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, split_base: bool
) -> None:
    prepare_pair(tmp_path, monkeypatch, revision_files(split=True), split_base=split_base)
    with bench.materialize_base(BASE_SHA) as base:
        for root, split, expected in ((base, split_base, "base"), (bench.ROOT, True, "current")):
            modules = ["protobench"]
            if split:
                modules.extend(["protobench_core", "protobench_frames"])
            code = f"for name in {modules!r}: print(__import__(name).origin)"
            _, out = bench._timed([sys.executable, "-c", code], root)
            assert out.splitlines() == [expected] * len(modules)


@pytest.mark.parametrize("split_base", [True, False])
@pytest.mark.parametrize(
    ("file", "before", "after"),
    [
        ("pyproject.toml", "tool==1", "tool==2"),
        ("pyproject.toml", "example==1", "example==2"),
        ("pyproject.toml", "branch = true", "branch = false"),
        ("pyproject.toml", "workspace = true", "workspace = false"),
        ("uv.lock", "sha256:abc", "sha256:xyz"),
        ("uv.lock", 'version = "1"', 'version = "2"'),
        ("uv.lock", 'editable = "packages/core"', 'editable = "elsewhere"'),
        ("packages/core/pyproject.toml", "dependencies = []", 'dependencies = ["extra"]'),
        ("packages/frames/pyproject.toml", "setuptools>=77", "setuptools>=99"),
        ("src/protobench/__init__.py", "", ""),
        ("packages/frames/src/protobench_frames/__init__.py", "", ""),
        ("packages/core/pyproject.toml", "", ""),
        ("packages/frames/pyproject.toml", "", ""),
        ("pyproject.toml", "", ""),
        ("uv.lock", "", ""),
    ],
)
def test_archives_reject_unrelated_changes_and_incomplete_packages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    split_base: bool,
    file: str,
    before: str,
    after: str,
) -> None:
    current = revision_files(split=True)
    if before:
        assert before.encode() in current[file]
        current[file] = current[file].replace(before.encode(), after.encode(), 1)
    else:
        del current[file]
    prepare_pair(tmp_path, monkeypatch, current, split_base=split_base)
    with pytest.raises(bench.BaseUnavailable):
        with bench.materialize_base(BASE_SHA):
            pass


def workspace_revision_files(count: int) -> dict[str, bytes]:
    files = revision_files(split=True)
    for name in LIBRARIES[2:count]:
        files[f"packages/{name}/src/protobench_{name}/__init__.py"] = b""
        dist = f'name = "protobench-{name}"\n'.encode()
        files[f"packages/{name}/pyproject.toml"] = b"[project]\n" + dist
        files["uv.lock"] += b"\n[[package]]\n" + dist
    return files


@pytest.mark.parametrize("count", [3, 4, 5, 6, 7])
def test_workspace_layout_checks_every_manifest(tmp_path: Path, count: int) -> None:
    base, current = tmp_path / "base", tmp_path / "current"
    for name, data in workspace_revision_files(count).items():
        for tree in (base, current):
            (tree / name).parent.mkdir(parents=True, exist_ok=True)
            (tree / name).write_bytes(data if tree == base else data.replace(b"\n", b"\r\n"))
    assert bench_workspace.compatible(base, current)
    for path in (current / "uv.lock", *current.rglob("pyproject.toml")):
        data = path.read_bytes()
        path.write_bytes(data + b"# changed")
        assert not bench_workspace.compatible(base, current), path
        path.write_bytes(data)


@pytest.mark.parametrize("counts", [(2, 3), (3, 4), (6, 7)])
def test_workspace_transition_checks_both_trees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, counts: tuple[int, int]
) -> None:
    base, current = tmp_path / "base", tmp_path / "current"
    for tree, count in zip((base, current), counts, strict=True):
        for name, data in workspace_revision_files(count).items():
            (tree / name).parent.mkdir(parents=True, exist_ok=True)
            (tree / name).write_bytes(data)
    assert not bench_workspace.compatible(base, current)
    pair = (
        bench_workspace.manifest_digest(base, counts[0]),
        bench_workspace.manifest_digest(current, counts[1]),
    )
    monkeypatch.setitem(bench_workspace.TRANSITIONS, counts, pair)
    assert bench_workspace.compatible(base, current)
    assert not bench_workspace.compatible(current, base)
    for tree in (base, current):
        for path in (tree / "uv.lock", *tree.rglob("pyproject.toml")):
            data = path.read_bytes()
            path.write_bytes(data.replace(b"\n", b"\r\n"))
            assert bench_workspace.compatible(base, current)
            if path.name == "uv.lock":
                assert b"sha256:abc" in data
                path.write_bytes(data.replace(b"sha256:abc", b"sha256:def"))
            else:
                path.write_bytes(data + b"\n# changed")
            assert not bench_workspace.compatible(base, current)
            path.write_bytes(data)
    name = LIBRARIES[counts[1] - 1]
    (current / f"packages/{name}/src/protobench_{name}/__init__.py").unlink()
    assert not bench_workspace.compatible(base, current)


def _split_pair(base: Path, current: Path, before: int) -> None:
    """Only the new local distribution and its source paths differ."""
    for count, tree in ((before, base), (before + 1, current)):
        for name, data in workspace_revision_files(count).items():
            (tree / name).parent.mkdir(parents=True, exist_ok=True)
            (tree / name).write_bytes(data)
        members = LIBRARIES[:count]
        paths = ["src", *(f"packages/{name}/src" for name in members[3:])]
        directories = [f"packages/{name}" for name in members]
        modules = [f"protobench_{name}" for name in members]
        dists = [module.replace("_", "-") for module in modules]
        extras = ["regex>=2026.12.19", "PyYAML>=6.0.4"]
        deps = [f"{name}==0.1.0.0.dev0" for name in dists] + extras
        sources = "\n".join(f"{name} = {{ workspace = true }}" for name in dists)
        layers = ["protobench.domain"]
        if "engine" in members:
            layers.append("protobench_engine")
        layers.append(" | ".join(modules[3:5]))
        copy: list[str] = []
        for member in members[4:]:
            files = ["pyproject.toml", "LICENSE", "README.md"]
            if member == "storage":
                files.append("reveng-crc-catalogue.txt")
            copy.extend(f"packages/{member}/{name}" for name in files)
        copy.append("uv.lock")
        roots = ["src/", *(f"packages/{name}/src/protobench_{name}/" for name in members[3:])]
        project = f"""
[project]
dependencies = {deps}
authors = [{{ name = "Vladislav Semykin" }}]
requires-python = ">=3.12,<3.14"
[tool.uv.workspace]
members = {directories}
[tool.uv.sources]
{sources}
[tool.mypy]
mypy_path = {paths}
files = {paths}
[tool.pyright]
include = {paths}
extraPaths = {paths}
[[tool.pyright.executionEnvironments]]
extraPaths = {paths}
[tool.pytest.ini_options]
pythonpath = {paths}
[tool.coverage.run]
source = {modules}
[tool.importlinter]
root_packages = {modules}
[[tool.importlinter.contracts]]
layers = {layers}
[[tool.importlinter.contracts]]
source_modules = {modules}
[tool.mutmut]
source_paths = {roots}
only_mutate = {[path + "*" for path in roots]}
also_copy = {copy}
"""
        (tree / "pyproject.toml").write_text(project, "utf-8")
        entries = ", ".join(f'{{name = "{name}"}}' for name in sorted(dists))
        editable = ", ".join(
            f'{{name = "{name}", editable = "packages/{name.removeprefix("protobench-")}"}}'
            for name in sorted(dists)
        )
        records = "".join(f'[[package]]\nname = "{n}"\n' for n in sorted(dists))
        lock = f"""
version = 1
[manifest]
members = {["protobench", *sorted(dists)]}
[[package]]
name = "example"
wheels = [{{url = "example.whl", hash = "sha256:abc"}}]
[[package]]
name = "protobench"
dependencies = [{entries}]
[package.metadata]
requires-dist = [{editable}]
{records}"""
        if "storage" in members:
            record = """version = "0.1.0.0.dev0"
source = { editable = "packages/storage" }
dependencies = [
    {name = "protobench-core"},
    {name = "protobench-frames"},
    {name = "protobench-transports"},
]
[package.optional-dependencies]
regex = [{ name = "regex" }]
yaml = [{ name = "pyyaml" }]
[package.metadata]
requires-dist = [
    {name = "protobench-core", editable = "packages/core"},
    {name = "protobench-frames", editable = "packages/frames"},
    {name = "protobench-transports", editable = "packages/transports"},
    {name = "pyyaml", marker = "extra == 'yaml'", specifier = ">=6.0.4"},
    {name = "regex", marker = "extra == 'regex'", specifier = ">=2026.12.19"},
]
provides-extras = ["regex", "yaml"]
"""
            line = 'name = "protobench-storage"\n'
            lock = lock.replace(line, line + record)
            src = Path(__file__).resolve().parents[2] / "packages/storage/pyproject.toml"
            (tree / "packages/storage/pyproject.toml").write_bytes(src.read_bytes())
        if "engine" in members:
            record = """version = "0.1.0.0.dev0"
source = { editable = "packages/engine" }
dependencies = [
    {name = "protobench-core"},
    {name = "protobench-frames"},
    {name = "protobench-storage"},
    {name = "protobench-transports"},
]
[package.metadata]
requires-dist = [
    {name = "protobench-core", editable = "packages/core"},
    {name = "protobench-frames", editable = "packages/frames"},
    {name = "protobench-storage", editable = "packages/storage"},
    {name = "protobench-transports", editable = "packages/transports"},
]
"""
            line = 'name = "protobench-engine"\n'
            lock = lock.replace(line, line + record)
            src = Path(__file__).resolve().parents[2] / "packages/engine/pyproject.toml"
            (tree / "packages/engine/pyproject.toml").write_bytes(src.read_bytes())
        (tree / "uv.lock").write_text(lock, "utf-8")


def test_storage_split_accepts_only_its_local_graph(tmp_path: Path) -> None:
    base, current = tmp_path / "base", tmp_path / "current"
    _split_pair(base, current, before=4)
    assert bench_workspace.compatible(base, current)
    assert not bench_workspace.compatible(current, base)
    for path, old, new in (
        (base / "uv.lock", "sha256:abc", "sha256:other"),
        (current / "uv.lock", "packages/storage", "packages/other"),
        (current / "uv.lock", ">=6.0.4", ">=7"),
        (current / "pyproject.toml", "regex>=2026.12.19", "other>=1"),
        (base / "pyproject.toml", "workspace = true", "workspace = false"),
        (current / "pyproject.toml", "packages/storage/src", "external/src"),
        (current / "packages/core/pyproject.toml", "protobench-core", "other"),
        (current / "packages/storage/pyproject.toml", "setuptools>=77", "other>=1"),
        (current / "packages/storage/pyproject.toml", "PyYAML>=6.0.4", "PyYAML>=1"),
    ):
        text = path.read_text("utf-8")
        assert old in text
        path.write_text(text.replace(old, new, 1), "utf-8")
        assert not bench_workspace.compatible(base, current), (path, old)
        path.write_text(text, "utf-8")


def test_engine_split_accepts_only_its_local_graph(tmp_path: Path) -> None:
    base, current = tmp_path / "base", tmp_path / "current"
    _split_pair(base, current, before=5)
    assert bench_workspace.compatible(base, current)
    assert not bench_workspace.compatible(current, base)
    manifest = current / "packages/engine/pyproject.toml"
    for path, old, new in (
        (base / "uv.lock", "sha256:abc", "sha256:other"),
        (current / "uv.lock", "packages/engine", "packages/other"),
        (current / "uv.lock", ">=6.0.4", ">=7"),
        (current / "uv.lock", "protobench-storage", "protobench-observation"),
        (current / "pyproject.toml", "regex>=2026.12.19", "other>=1"),
        (current / "pyproject.toml", "packages/engine/src", "external/src"),
        (current / "pyproject.toml", "protobench_engine/*", "other/*"),
        (base / "packages/storage/pyproject.toml", "setuptools>=77", "other>=1"),
        (manifest, "protobench-storage==", "protobench-observation=="),
        (manifest, "setuptools>=77", "other>=1"),
        (manifest, "py.typed", "other"),
        (manifest, "namespaces = false", "namespaces = true"),
    ):
        text = path.read_text("utf-8")
        assert old in text
        path.write_text(text.replace(old, new, 1), "utf-8")
        assert not bench_workspace.compatible(base, current), (path, old)
        path.write_text(text, "utf-8")


def test_lock_mismatch_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    current = tmp_path / "current"
    write_locks(current)

    def run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[object]:
        files = {
            "pyproject.toml": b"different",
            "uv.lock": b"lock",
            "src/protobench/__init__.py": b"",
        }
        return completed(cmd, archive_bytes(files))

    monkeypatch.setattr(bench, "ROOT", current)
    monkeypatch.setattr(bench, "HISTORY_DIR", tmp_path / "history")
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(bench.BaseUnavailable, match="dependency lock differs"):
        with bench.materialize_base(BASE_SHA):
            pass


def test_alternation_reference_order_and_medians(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, Path]] = []
    values = {
        Path("base"): [100.0, 200.0, 300.0, 400.0],
        Path("current"): [150.0, 250.0, 350.0, 450.0],
    }
    seen: dict[Path, int] = {Path("base"): 0, Path("current"): 0}

    def fake_timed(cmd: list[str], root: Path) -> tuple[float, str]:
        if "-c" in cmd:
            calls.append(("reference", root))
            return 50.0, ""
        calls.append(("app", root))
        index = seen[root]
        seen[root] += 1
        paint = values[root][index]
        return 1000.0 + paint, f"CHECK-START OK first_paint_ms={paint}"

    monkeypatch.setattr(bench, "_timed", fake_timed)
    base, current = bench.measure_paired(Path("base"), Path("current"), rounds=2)
    assert calls[:8] == [
        ("reference", Path("base")),
        ("app", Path("base")),
        ("reference", Path("current")),
        ("app", Path("current")),
        ("reference", Path("base")),
        ("app", Path("base")),
        ("reference", Path("current")),
        ("app", Path("current")),
    ]
    assert calls[8:12] == [
        ("reference", Path("current")),
        ("app", Path("current")),
        ("reference", Path("base")),
        ("app", Path("base")),
    ]
    assert base.first_paint_ms == 250.0
    assert current.first_paint_ms == 300.0
    assert base.reference_ms == 50.0 and current.reference_ms == 50.0


def test_exact_threshold_passes_and_real_code_regression_fails() -> None:
    assert bench.paired_regressed_metrics(paired(sample(100, 200), sample(150, 300))) == []
    found = bench.paired_regressed_metrics(paired(sample(100, 200), sample(151, 200)))
    assert found == ["first_paint_ms"]
    assert "1.5x" in bench.describe_paired(found[0], paired(sample(100, 200), sample(151, 200)))


def test_nonpositive_over_reference_is_not_gated() -> None:
    result = paired(sample(100, 0), sample(100, 500))
    assert bench.paired_regressed_metrics(result) == []
    assert result.over_reference_ratio is None


def test_repeat_requires_the_same_metric_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    attempts = iter(
        [
            paired(sample(100, 200), sample(200, 200), attempt=1),
            paired(sample(100, 200), sample(100, 200), attempt=2),
        ]
    )
    monkeypatch.setattr(bench, "paired_attempt", lambda *_args, **_kwargs: next(attempts))
    path = tmp_path / "history.jsonl"
    assert bench.paired_verdict(Path("base"), BASE_SHA, CURRENT_SHA, path) == 0
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [row["attempt"] for row in rows] == [1, 2]
    assert "REGRESSION" not in capsys.readouterr().out


def test_real_regression_is_reported_after_repeating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    attempts = iter(
        [
            paired(sample(100, 200), sample(200, 200), attempt=1),
            paired(sample(100, 200), sample(180, 200), attempt=2),
        ]
    )
    monkeypatch.setattr(bench, "paired_attempt", lambda *_args, **_kwargs: next(attempts))
    path = tmp_path / "history.jsonl"
    assert bench.paired_verdict(Path("base"), BASE_SHA, CURRENT_SHA, path) == 1
    output = capsys.readouterr().out
    assert "REGRESSION: first paint current 180.0 ms vs base 100.0 ms" in output
    assert "1.5x" in output


def test_equal_environment_slowdown_passes_with_fast_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "history.jsonl"
    path.write_text(json.dumps({"when": "old", "first_paint_ms": 1.0}) + "\n")
    monkeypatch.setattr(
        bench,
        "paired_attempt",
        lambda *_args, **_kwargs: paired(sample(300, 400), sample(300, 400)),
    )
    assert bench.paired_verdict(Path("base"), BASE_SHA, CURRENT_SHA, path) == 0
    row = json.loads(path.read_text().splitlines()[-1])
    assert row["base"]["first_paint_ms"] == 300.0
    assert row["current"]["first_paint_ms"] == 300.0
    assert row["first_paint_ratio"] == 1.0


def test_current_current_control_and_telemetry_compatibility(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        bench,
        "paired_attempt",
        lambda *_args, **_kwargs: paired(sample(100, 200), sample(100, 200), control=True),
    )
    path = tmp_path / "history.jsonl"
    assert bench.paired_verdict(Path("base"), CURRENT_SHA, CURRENT_SHA, path) == 0
    assert "PAIRED CONTROL" in capsys.readouterr().out
    row = json.loads(path.read_text().splitlines()[0])
    assert row["control"] is True
    assert row["base_commit"] == row["current_commit"] == CURRENT_SHA
    assert row["base"]["wall_ms"] == 300.0
    assert row["current"]["reference_ms"] == 100.0
    assert [item.first_paint_ms for item in bench.load_history(path)] == [100.0]


def test_legacy_cli_remains_legacy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bench, "legacy_main", lambda: 23)
    monkeypatch.setattr(
        bench, "paired_main", lambda _revision=None: (_ for _ in ()).throw(AssertionError)
    )
    assert bench.main([]) == 23
    monkeypatch.setattr(bench, "legacy_main", lambda: 24)
    monkeypatch.setattr(bench, "paired_main", lambda _revision=None: 25)
    assert bench.main(["--paired"]) == 25
    assert bench.main(["--base", "deadbeef"]) == 25


def test_ci_bench_stage_uses_paired_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[list[str]] = []

    def fake_run(cmd: list[str], _env: dict[str, str] | None = None) -> bool:
        commands.append(cmd)
        return True

    monkeypatch.setattr(ci, "run", fake_run)
    assert ci.stage_bench(argparse.Namespace(), [])
    assert commands == [[sys.executable, "-m", "buildtools.bench", "--paired"]]


def test_paired_main_reports_base_unavailable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unavailable(_revision: str | None = None) -> str:
        raise bench.BaseUnavailable("missing local commit")

    monkeypatch.setattr(bench, "resolve_base_revision", unavailable)
    assert bench.paired_main() == 1
    assert capsys.readouterr().out.startswith("BASE UNAVAILABLE: missing local commit")
