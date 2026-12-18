"""Recursive cache discovery is dry-run first and never escapes its root or protected trees."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from buildtools import clean_caches  # noqa: E402

pytestmark = pytest.mark.unit


def make_file(path: Path, text: str = "cache") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8")
    return path


def relative_paths(paths: list[Path], root: Path) -> list[str]:
    return [path.relative_to(root).as_posix() for path in paths]


def test_nested_discovery_covers_every_cache_name_and_is_sorted(tmp_path: Path) -> None:
    expected = [
        "nested/deep/.cache",
        "nested/deep/.hypothesis",
        "nested/deep/.mypy_cache",
        "nested/deep/.pytest_cache",
        "nested/deep/.ruff_cache",
        "nested/deep/__pycache__",
        "nested/deep/bytecode.pyc",
        "nested/deep/optimized.pyo",
        "top.pyc",
    ]
    for name in expected:
        path = tmp_path / name
        if path.suffix in (".pyc", ".pyo"):
            make_file(path)
        else:
            path.mkdir(parents=True)
    make_file(tmp_path / "nested/deep/source.py", "answer = 42\n")

    assert relative_paths(clean_caches.find_caches(tmp_path), tmp_path) == sorted(expected)


def test_default_root_is_cwd_and_dry_run_preserves_everything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cache = tmp_path / "project/.pytest_cache"
    cache.mkdir(parents=True)
    bytecode = make_file(tmp_path / "project/module.pyc")
    monkeypatch.chdir(tmp_path)

    assert clean_caches.main([]) == 0

    assert capsys.readouterr().out.splitlines() == [
        "project/.pytest_cache",
        "project/module.pyc",
        "Total: 2 candidate(s) (dry run; nothing deleted)",
    ]
    assert cache.is_dir()
    assert bytecode.is_file()


def test_apply_deletes_cache_directories_and_bytecode(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cache = tmp_path / "one/two/__pycache__"
    make_file(cache / "module.pyc")
    pytest_cache = tmp_path / ".pytest_cache"
    pytest_cache.mkdir()
    bytecode = make_file(tmp_path / "one/two/module.pyo")

    assert clean_caches.main([str(tmp_path), "--apply"]) == 0

    assert not cache.exists()
    assert not pytest_cache.exists()
    assert not bytecode.exists()
    assert capsys.readouterr().out.splitlines()[-1] == "Deleted: 3 candidate(s)"


def test_protected_trees_are_pruned_even_when_they_contain_caches(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    protected_names = (
        ".git",
        "venv312",
        ".venv",
        "venv",
        "build",
        "dist",
        "mutants",
        "release",
        "release-output",
        "release_windows",
        "ProtoBench-0.1.0.0-pyinstaller-6.22.3-python3.12-windows-x86_64",
        "ProtoBench.app",
    )
    protected_files = [
        make_file(tmp_path / name / "nested/__pycache__/module.pyc") for name in protected_names
    ]
    ordinary_cache = tmp_path / "src/.cache"
    ordinary_cache.mkdir(parents=True)

    assert clean_caches.main([str(tmp_path), "--apply"]) == 0

    assert all(path.is_file() for path in protected_files)
    assert not ordinary_cache.exists()
    assert capsys.readouterr().out.splitlines() == [
        "src/.cache",
        "Deleted: 1 candidate(s)",
    ]


def test_source_files_and_cache_like_names_are_preserved(tmp_path: Path) -> None:
    sources = [
        make_file(tmp_path / "src/package/module.py", "value = 1\n"),
        make_file(tmp_path / "src/package/module.pyi"),
        make_file(tmp_path / "src/package/module.pyc.txt"),
        make_file(tmp_path / "src/package/bytecode.PYC"),
    ]
    cache_like = tmp_path / "src/__pycache__backup"
    cache_like.mkdir(parents=True)

    assert clean_caches.main([str(tmp_path), "--apply"]) == 0

    assert all(path.is_file() for path in sources)
    assert cache_like.is_dir()


def test_candidate_symlinks_are_unlinked_without_touching_targets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    directory_target = tmp_path / "outside/directory-target"
    target_file = make_file(directory_target / "keep.pyc")
    file_target = make_file(tmp_path / "outside/file-target", "keep")
    linked_cache = root / "__pycache__"
    linked_bytecode = root / "module.pyc"
    try:
        linked_cache.symlink_to(directory_target, target_is_directory=True)
        linked_bytecode.symlink_to(file_target)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"symlinks are unavailable: {exc}")

    assert clean_caches.main([str(root), "--apply"]) == 0

    assert not linked_cache.is_symlink()
    assert not linked_bytecode.is_symlink()
    assert directory_target.is_dir()
    assert target_file.read_text("utf-8") == "cache"
    assert file_target.read_text("utf-8") == "keep"
    assert capsys.readouterr().out.splitlines()[-1] == "Deleted: 2 candidate(s)"


def test_noncandidate_directory_symlink_is_not_followed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside_cache = tmp_path / "outside/.cache"
    outside_cache.mkdir(parents=True)
    linked_directory = root / "linked"
    try:
        linked_directory.symlink_to(tmp_path / "outside", target_is_directory=True)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"directory symlinks are unavailable: {exc}")

    assert clean_caches.main([str(root), "--apply"]) == 0

    assert linked_directory.is_symlink()
    assert outside_cache.is_dir()
    assert capsys.readouterr().out.splitlines() == ["Total: 0 candidate(s)"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junctions")
def test_noncandidate_directory_junction_is_not_followed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside_cache = outside / ".cache"
    kept = make_file(outside_cache / "keep.pyc")
    linked_directory = root / "linked"
    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(linked_directory), str(outside)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert created.returncode == 0, created.stdout + created.stderr
    assert linked_directory.is_junction()
    assert not linked_directory.is_symlink()

    assert clean_caches.main([str(root), "--apply"]) == 0

    assert clean_caches.find_caches(root) == []
    assert linked_directory.is_junction()
    assert kept.read_text("utf-8") == "cache"
    assert outside_cache.is_dir()
    assert capsys.readouterr().out.splitlines() == ["Total: 0 candidate(s)"]


def test_cache_root_itself_is_never_deleted(tmp_path: Path) -> None:
    root = tmp_path / ".cache"
    nested_cache = root / "nested/__pycache__"
    nested_cache.mkdir(parents=True)
    bytecode = make_file(root / "direct.pyc")
    source = make_file(root / "nested/source.py", "value = 1\n")

    assert clean_caches.main([str(root), "--apply"]) == 0

    assert root.is_dir()
    assert not nested_cache.exists()
    assert not bytecode.exists()
    assert source.read_text("utf-8") == "value = 1\n"


def test_invalid_roots_report_an_error_without_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    regular_file = make_file(tmp_path / "file", "not a directory")
    for root in (tmp_path / "missing", regular_file):
        assert clean_caches.main([str(root)]) != 0
        captured = capsys.readouterr()
        assert "clean_caches: error:" in captured.err
        assert str(root) in captured.err
        assert "Traceback" not in captured.err
        assert captured.out == ""
