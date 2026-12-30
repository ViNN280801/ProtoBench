"""The application and its independently installable libraries."""

from __future__ import annotations

import argparse
import os
import re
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

LIBRARIES: dict[str, tuple[str, ...]] = {
    "core": (),
    "frames": ("core",),
    "transports": ("core",),
    "observation": ("core", "frames"),
    "storage": ("core", "frames", "transports"),
    "engine": ("core", "frames", "storage", "transports"),
    "ui": ("core", "engine", "frames", "observation", "storage", "transports"),
}
UI_RUNTIME = {
    "numpy": "numpy>=2.0",
    "psutil": "psutil>=7.2.2",
    "pyside6-essentials": "PySide6-Essentials>=6.9.3,<6.10",
    "pyqtgraph": "pyqtgraph>=0.14.0,<0.15",
    "pyyaml": "PyYAML>=6.0.4",
    "regex": "regex>=2026.12.19",
}
SOURCES = [ROOT / "src", *(ROOT / "packages" / name / "src" for name in LIBRARIES)]


def test_local_package_graph_and_notices() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    uv = config["tool"]["uv"]
    assert uv["workspace"]["members"] == [f"packages/{name}" for name in LIBRARIES]
    resources = ROOT / "packages/ui/src/protobench_ui/resources"
    records = tomllib.loads((resources / "licences.toml").read_text("utf-8"))["component"]
    lock = tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))
    records_by_name = {record["name"]: record for record in lock["package"]}
    expected: dict[str, str] = {}
    for name in LIBRARIES:
        path = ROOT / "packages" / name
        project = tomllib.loads((path / "pyproject.toml").read_text("utf-8"))["project"]
        dist = f"protobench-{name}"
        assert project["name"] == dist
        assert project["requires-python"] == config["project"]["requires-python"]
        runtime = UI_RUNTIME if name == "ui" else {}
        local = [f"protobench-{dep}" for dep in LIBRARIES[name]]
        assert project["dependencies"] == [
            *(expected[dep] for dep in LIBRARIES[name]),
            *runtime.values(),
        ]
        assert records_by_name[dist].get("dependencies", []) == [
            {"name": dep} for dep in sorted([*local, *runtime])
        ]
        assert uv["sources"][dist] == {"workspace": True}
        assert records_by_name[dist]["source"] == {"editable": f"packages/{name}"}
        assert {"name": dist} in records_by_name["protobench"]["dependencies"]
        expected[name] = f"{dist}=={project['version']}"
        assert project["license"] == "MIT"
        assert (path / "LICENSE").read_text("utf-8") == (ROOT / "LICENSE").read_text("utf-8")
        (record,) = (item for item in records if dist in item.get("packages", []))
        assert record["version"] == project["version"]
        assert record["licence"] == project["license"]
        assert (path / "src" / f"protobench_{name}" / "py.typed").is_file()
    assert set(expected.values()) <= set(config["project"]["dependencies"])
    notice = "reveng-crc-catalogue.txt"
    for name in ("frames", "storage"):
        path = ROOT / "packages" / name
        project = tomllib.loads((path / "pyproject.toml").read_text("utf-8"))["project"]
        assert project["license-files"] == ["LICENSE", notice]
        assert (path / notice).read_text("utf-8") == (resources / "licences" / notice).read_text(
            "utf-8"
        )


def test_ui_owns_public_resources_without_desktop_payloads() -> None:
    project = tomllib.loads((ROOT / "packages/ui/pyproject.toml").read_text("utf-8"))
    desktop = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    assert set(UI_RUNTIME.values()) <= set(desktop["project"]["dependencies"])
    assert all(not dep.startswith("protobench==") for dep in project["project"]["dependencies"])
    assert desktop["tool"]["setuptools"]["package-data"]["protobench"] == ["py.typed"]
    resources = ROOT / "packages/ui/src/protobench_ui/resources"
    assert not (ROOT / "src/protobench/resources").is_dir()
    assert not (resources / "library").exists()
    for file in ("actions.toml", "locales/en.toml", "themes/dark.toml", "licences/MIT.txt"):
        assert (resources / file).is_file()
    assert package.RESOURCES == resources


def test_storage_extras_reuse_desktop_requirements() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    storage = ROOT / "packages/storage/pyproject.toml"
    extras = tomllib.loads(storage.read_text("utf-8"))["project"]["optional-dependencies"]
    assert extras == {"yaml": ["PyYAML>=6.0.4"], "regex": ["regex>=2026.12.19"]}
    lock = tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))
    packages = {record["name"]: record for record in lock["package"]}
    optional = packages["protobench-storage"]["optional-dependencies"]
    assert optional == {"yaml": [{"name": "pyyaml"}], "regex": [{"name": "regex"}]}
    for extra, requirements in extras.items():
        assert set(requirements) <= set(config["project"]["dependencies"])
        assert optional[extra][0] in packages["protobench"]["dependencies"]


def test_driver_extras_reuse_desktop_requirements() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    transport = ROOT / "packages/transports/pyproject.toml"
    extras = tomllib.loads(transport.read_text("utf-8"))["project"]["optional-dependencies"]
    assert extras == {
        "serial": ["pyserial>=3.5"],
        "usb": ["pyusb>=1.3.1", "libusb-package>=1.0.30.1"],
        "hid": ["hidapi>=0.16.0; sys_platform != 'linux'"],
    }
    for group in extras.values():
        assert set(group) <= set(config["project"]["dependencies"])
    lock = tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))
    packages = {record["name"]: record for record in lock["package"]}
    app = packages["protobench"]
    backend = packages["protobench-transports"]
    assert backend["dependencies"] == [{"name": "protobench-core"}]
    assert set(backend["optional-dependencies"]) == set(extras)
    for drivers in backend["optional-dependencies"].values():
        assert drivers
        for driver in drivers:
            assert driver in app["dependencies"]
            assert "registry" in packages[driver["name"]]["source"]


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
    assert len(commands) == len(LIBRARIES) + 1
    args_expected = [arg for name in LIBRARIES for arg in ("-e", f"packages/{name}")]
    args_expected.extend(["-e", ".[dev]"])
    assert commands[0][-len(args_expected) :] == args_expected


@pytest.mark.parametrize(
    ("script", "library"),
    [
        ("tests/test_packages.py", "frames"),
        ("examples/frame_roundtrip.py", "frames"),
        ("tests/test_transports.py", "transports"),
        ("tests/test_backends.py", "transports"),
        ("examples/transport_loopback.py", "transports"),
        ("tests/test_observation.py", "observation"),
        ("tests/test_traces.py", "observation"),
        ("examples/observation_log.py", "observation"),
        ("examples/observation_trace.py", "observation"),
        ("tests/test_documents.py", "storage"),
        ("tests/test_storage_journal.py", "storage"),
        ("examples/documents.py", "storage"),
        ("examples/run_journal.py", "storage"),
        ("tests/test_engine_session.py", "engine"),
        ("tests/test_engine_programs.py", "engine"),
        ("examples/engine_session.py", "engine"),
        ("examples/run_program.py", "engine"),
    ],
)
def test_standalone_consumer_from_source(script: str, library: str, tmp_path: Path) -> None:
    """Exercise the public API without the desktop application or site-packages."""
    sources = [ROOT / "packages" / name / "src" for name in (*LIBRARIES[library], library)]
    result = subprocess.run(
        [
            sys.executable,
            "-P",
            # Mutations import the mutmut runtime from site-packages.
            *([] if ROOT.name == "mutants" else ["-S"]),
            "-B",
            str(ROOT / "packages" / script),
        ],
        cwd=tmp_path,
        env=dict(os.environ, PYTHONPATH=os.pathsep.join(str(p) for p in sources)),
        stderr=subprocess.PIPE,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    if script.startswith("tests/"):
        # A unittest module without its main entry point also exits successfully.
        assert re.search(r"^Ran [1-9]\d* tests?\b", result.stderr, re.MULTILINE), result.stderr
