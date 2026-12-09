"""Architecture rules checked on the source (AST), next to the import-linter contracts.

import-linter cannot forbid subpackages of external packages, so the Qt module rules live
here; the test also guards the undo model and the lazy-import rule.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

from protobench.lazy import LAZY_MODULES

SRC = Path(__file__).resolve().parents[2] / "src" / "protobench"
STDLIB = sys.stdlib_module_names

# mutmut rewrites the sources in mutants/ with imports of its trampoline.
pytestmark = pytest.mark.skipif("mutants" in SRC.parts, reason="mutated copy of the sources")


def imports_of(path: Path) -> list[str]:
    """Absolute module names imported by ``path`` (relative imports are not used)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{path}: relative import"
            assert node.module is not None
            names.append(node.module)
            names.extend(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def modules(layer: str) -> list[Path]:
    return sorted((SRC / layer).rglob("*.py"))


def outside(names: list[str], allowed: tuple[str, ...]) -> list[str]:
    def ok(name: str) -> bool:
        root = name.split(".", 1)[0]
        return root in STDLIB or any(name == a or name.startswith(a + ".") for a in allowed)

    return sorted({n for n in names if not ok(n)})


@pytest.mark.parametrize(
    ("layer", "allowed"),
    [
        ("domain", ("protobench.domain",)),
        ("application", ("protobench.domain", "protobench.application")),
        ("presentation/viewmodels", ("protobench.domain", "protobench.application")),
    ],
)
def test_core_layers_import_only_the_stdlib_and_inner_layers(
    layer: str, allowed: tuple[str, ...]
) -> None:
    files = modules(layer)
    assert files
    for path in files:
        assert outside(imports_of(path), allowed) == [], path


def test_infrastructure_imports_only_qtcore_of_qt() -> None:
    allowed = ("protobench.domain", "protobench.application", "protobench.infrastructure")
    for path in modules("infrastructure"):
        names = imports_of(path)
        qt = [n for n in names if n.split(".")[0] in ("PySide6", "shiboken6")]
        assert all(n == "PySide6.QtCore" or n.startswith("PySide6.QtCore.") for n in qt), path
        assert outside([n for n in names if n not in qt], allowed) == [], path


def test_presentation_never_imports_infrastructure() -> None:
    for path in modules("presentation"):
        assert not [n for n in imports_of(path) if n.startswith("protobench.infrastructure")], path


def test_only_lazy_module_imports_heavy_libraries() -> None:
    for path in SRC.rglob("*.py"):
        if path.name == "lazy.py":
            continue
        roots = {n.split(".", 1)[0] for n in imports_of(path)}
        assert not roots & set(LAZY_MODULES), path


def test_only_edits_replaces_a_document_snapshot() -> None:
    offenders = [
        path
        for path in SRC.rglob("*.py")
        if path.name != "edits.py" and "._replace(" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


def test_helper_finds_violations(tmp_path: Path) -> None:
    sample = tmp_path / "m.py"
    sample.write_text("import os\nimport PySide6.QtWidgets\nfrom protobench.app import x\n")
    assert outside(imports_of(sample), ("protobench.domain",)) == [
        "PySide6.QtWidgets",
        "protobench.app",
        "protobench.app.x",
    ]
