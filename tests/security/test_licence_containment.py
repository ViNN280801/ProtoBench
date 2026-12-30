"""Licence resources stay inside their root even when a record bypasses the checker."""

from __future__ import annotations

from pathlib import Path

import pytest
from support import needs_symlinks

from protobench import resource_files
from protobench.application.licences import LicencesError
from protobench_ui import resource_files as ui_resources

_HOSTILE_TEXT_NAMES = [
    "../outside.txt",
    "/outside.txt",
    "C:/outside.txt",
    "C:\\outside.txt",
    "//server/share/outside.txt",
    "\\\\server\\share\\outside.txt",
    "..\\outside.txt",
    "MIT.txt:stream",
]


def licence_resources(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    root = tmp_path / "resources"
    (root / "licences").mkdir(parents=True)
    (root / "outside.txt").write_text("outside", encoding="utf-8")
    assert resource_files.read_licence_resource is ui_resources.read_licence_resource
    monkeypatch.setattr(ui_resources, "resources_dir", lambda: root)
    return root


@pytest.mark.parametrize("name", _HOSTILE_TEXT_NAMES)
def test_runtime_refuses_an_unsafe_licence_text(
    name: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    licence_resources(monkeypatch, tmp_path)

    with pytest.raises(LicencesError):
        resource_files.read_licence_resource(name)


def test_runtime_refuses_an_absolute_licence_text_even_inside_the_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = licence_resources(monkeypatch, tmp_path)
    text = root / "licences" / "MIT.txt"
    text.write_text("MIT", encoding="utf-8")

    with pytest.raises(LicencesError):
        resource_files.read_licence_resource(str(text))


@needs_symlinks
def test_runtime_refuses_a_licence_text_symlink_that_leaves_the_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = licence_resources(monkeypatch, tmp_path)
    (root / "licences" / "MIT.txt").symlink_to(root / "outside.txt")

    with pytest.raises(LicencesError):
        resource_files.read_licence_resource("MIT.txt")


def test_runtime_reads_a_safe_nested_licence_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = licence_resources(monkeypatch, tmp_path)
    nested = root / "licences" / "nested"
    nested.mkdir()
    (nested / "MIT.txt").write_bytes(b"nested MIT")

    assert resource_files.read_licence_resource("nested/./MIT.txt") == b"nested MIT"
