"""List or remove development caches below a root without entering protected trees."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

CACHE_DIRECTORIES = frozenset(
    {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".hypothesis", ".cache"}
)
BYTECODE_SUFFIXES = (".pyc", ".pyo")
PROTECTED_DIRECTORIES = frozenset(
    {".git", "venv312", ".venv", "venv", "build", "dist", "mutants", "release"}
)


def _is_protected_directory(name: str) -> bool:
    return (
        name in PROTECTED_DIRECTORIES
        or name.startswith(("release-", "release_"))
        or "-pyinstaller-" in name
        or name.endswith(".app")
    )


def _relative_name(root: Path, path: Path) -> str:
    try:
        relative = path.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"candidate is outside ROOT {root}: {path}") from exc
    if not relative.parts or ".." in relative.parts:
        raise ValueError(f"refusing to delete ROOT or a path outside it: {path}")
    return relative.as_posix()


def find_caches(root: Path) -> list[Path]:
    """Return cache paths below the resolved ``root``, sorted by relative POSIX name."""
    if any(_is_protected_directory(part) for part in root.parts):
        return []
    candidates: list[Path] = []
    pending = [root]
    while pending:
        directory = pending.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                path = Path(entry.path)
                if entry.is_junction():
                    continue
                if entry.is_symlink():
                    if entry.name in CACHE_DIRECTORIES or entry.name.endswith(BYTECODE_SUFFIXES):
                        candidates.append(path)
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if _is_protected_directory(entry.name):
                        continue
                    if entry.name in CACHE_DIRECTORIES:
                        candidates.append(path)
                    else:
                        pending.append(path)
                elif entry.name.endswith(BYTECODE_SUFFIXES):
                    candidates.append(path)
    return sorted(candidates, key=lambda path: _relative_name(root, path))


def _delete_candidate(root: Path, candidate: Path) -> None:
    _relative_name(root, candidate)
    try:
        candidate.parent.resolve(strict=True).relative_to(root)
    except ValueError as exc:
        raise ValueError(f"candidate parent is outside ROOT {root}: {candidate}") from exc
    if candidate.is_symlink() or not candidate.is_dir():
        candidate.unlink()
    else:
        resolved = candidate.resolve(strict=True)
        _relative_name(root, resolved)
        shutil.rmtree(candidate)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", metavar="ROOT", nargs="?", type=Path, default=Path.cwd())
    parser.add_argument("--apply", action="store_true", help="delete the candidates")
    return parser


def main(argv: list[str] | None = None) -> int:
    """``python -m buildtools.clean_caches [ROOT] [--apply]``."""
    args = build_parser().parse_args(argv)
    try:
        try:
            root = args.root.expanduser().resolve(strict=True)
        except OSError as exc:
            detail = exc.strerror or str(exc)
            raise ValueError(f"cannot resolve ROOT {args.root}: {detail}") from exc
        if not root.is_dir():
            raise ValueError(f"ROOT is not a directory: {root}")
        candidates = find_caches(root)
        names = [_relative_name(root, path) for path in candidates]
        for name in names:
            print(name)
        if args.apply and candidates:
            for candidate in candidates:
                _delete_candidate(root, candidate)
            print(f"Deleted: {len(candidates)} candidate(s)")
        else:
            suffix = " (dry run; nothing deleted)" if not args.apply else ""
            print(f"Total: {len(candidates)} candidate(s){suffix}")
    except (OSError, ValueError) as exc:
        print(f"clean_caches: error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
