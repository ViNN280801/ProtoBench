"""The application and its two independently installable libraries."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ci  # noqa: E402
from buildtools import nuitka_build, package  # noqa: E402

LIBRARIES = ("core", "frames")
SOURCES = [ROOT / "src", *(ROOT / "packages" / name / "src" for name in LIBRARIES)]


def test_local_package_graph_and_notices() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    uv = config["tool"]["uv"]
    assert uv["workspace"]["members"] == ["packages/core", "packages/frames"]
    resources = ROOT / "src" / "protobench" / "resources"
    records = tomllib.loads((resources / "licences.toml").read_text("utf-8"))["component"]
    expected: list[str] = []
    for name in LIBRARIES:
        path = ROOT / "packages" / name
        project = tomllib.loads((path / "pyproject.toml").read_text("utf-8"))["project"]
        dist = f"protobench-{name}"
        assert project["name"] == dist
        assert project["requires-python"] == config["project"]["requires-python"]
        assert project["dependencies"] == expected
        assert uv["sources"][dist] == {"workspace": True}
        expected.append(f"{dist}=={project['version']}")
        assert project["license"] == "MIT"
        assert (path / "LICENSE").read_text("utf-8") == (ROOT / "LICENSE").read_text("utf-8")
        (record,) = (item for item in records if dist in item.get("packages", []))
        assert record["version"] == project["version"]
        assert record["licence"] == project["license"]
        assert (path / "src" / f"protobench_{name}" / "py.typed").is_file()
    assert set(expected) <= set(config["project"]["dependencies"])
    notice = "reveng-crc-catalogue.txt"
    assert (ROOT / "packages" / "frames" / notice).read_text("utf-8") == (
        resources / "licences" / notice
    ).read_text("utf-8")


def test_builders_prefer_checkout_sources() -> None:
    paths = [str(p) for p in SOURCES]
    original = {"PYTHONPATH": os.pathsep.join(["other", paths[-1]])}
    env = nuitka_build.environment(original)
    assert env["PYTHONPATH"].split(os.pathsep) == [*paths, "other"]
    cmd = package._pyinstaller_cmd(Path("entry.py"))
    for source in paths:
        assert f"--paths={source}" in cmd


def test_editable_install_and_stamp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[list[str]] = []

    def record(command: Sequence[str]) -> bool:
        commands.append(list(command))
        return True

    monkeypatch.setattr(ci, "inside", lambda: False)
    monkeypatch.setattr(ci, "run", record)
    monkeypatch.setattr(ci, "ROOT", tmp_path)
    monkeypatch.setattr(ci, "stamp_path", lambda: tmp_path / "stamp")
    args = argparse.Namespace(skip_install=False, force_install=False)
    assert ci.stage_env(args, ["test"])
    for name in LIBRARIES:
        file = tmp_path / "packages" / name / "pyproject.toml"
        file.parent.mkdir(parents=True)
        file.write_text("new", "utf-8")
        assert ci.stage_env(args, ["test"])
    assert len(commands) == 3
    assert commands[0][-6:] == ["-e", "packages/core", "-e", "packages/frames", "-e", ".[dev]"]


@pytest.mark.parametrize("script", ["tests/test_packages.py", "examples/frame_roundtrip.py"])
def test_standalone_consumer_from_source(script: str, tmp_path: Path) -> None:
    """Exercise the public API without the desktop application or site-packages."""
    subprocess.run(
        [
            sys.executable,
            "-P",
            # Mutations import the mutmut runtime from site-packages.
            *([] if ROOT.name == "mutants" else ["-S"]),
            "-B",
            str(ROOT / "packages" / script),
        ],
        cwd=tmp_path,
        env=dict(os.environ, PYTHONPATH=os.pathsep.join(str(p) for p in SOURCES[1:])),
        check=True,
        timeout=30,
    )
