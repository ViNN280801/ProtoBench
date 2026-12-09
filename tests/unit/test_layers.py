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


def _targets(node: ast.AST) -> list[ast.expr]:
    """The expressions a statement assigns to, deletes or binds."""
    match node:
        case ast.Assign():
            found = list(node.targets)
        case ast.AugAssign() | ast.AnnAssign() | ast.For() | ast.AsyncFor():
            found = [node.target]
        case ast.Delete():
            found = list(node.targets)
        case ast.withitem():
            found = [node.optional_vars] if node.optional_vars is not None else []
        case ast.comprehension():
            found = [node.target]
        case _:
            return []
    flat: list[ast.expr] = []
    while found:
        target = found.pop()
        if isinstance(target, ast.Tuple | ast.List):
            found.extend(target.elts)
        elif isinstance(target, ast.Starred):
            found.append(target.value)
        else:
            flat.append(target)
    return flat


def _is_private(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def foreign_private_writes(source: str) -> list[str]:
    """Writes to a private attribute of an object other than ``self`` / ``cls``.

    Covers assignment (plain, augmented, annotated, tuple, ``for``, ``with``, ``del``) and
    ``setattr`` / ``delattr`` with a constant private name. Each finding is ``line: text``."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        for target in _targets(node):
            if not (isinstance(target, ast.Attribute) and _is_private(target.attr)):
                continue
            base = target.value
            if not (isinstance(base, ast.Name) and base.id in ("self", "cls")):
                found.append(f"{target.lineno}: {ast.unparse(target)}")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("setattr", "delattr")
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
            and _is_private(node.args[1].value)
        ):
            base = node.args[0]
            if not (isinstance(base, ast.Name) and base.id in ("self", "cls")):
                found.append(f"{node.lineno}: {ast.unparse(node)}")
    return sorted(found)


def private_calls(source: str, name: str) -> list[int]:
    """Lines that call a method ``name`` on some object (``x.name(...)``)."""
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == name
    ]


def test_no_code_writes_a_private_attribute_of_another_object() -> None:
    offenders = {
        str(path.relative_to(SRC)): found
        for layer in ("domain", "application", "presentation")
        for path in modules(layer)
        if (found := foreign_private_writes(path.read_text(encoding="utf-8")))
    }
    assert offenders == {}


def test_only_edits_replaces_a_document_snapshot() -> None:
    offenders = [
        path
        for path in SRC.rglob("*.py")
        if path.name != "edits.py" and private_calls(path.read_text(encoding="utf-8"), "_replace")
    ]
    assert offenders == []


@pytest.mark.parametrize(
    "source",
    [
        "document._snapshot = x",
        "a.b._c += 1",
        "obj._x: int = 1",
        "left._a, right._b = 1, 2",
        "for item._i in items: pass",
        "with open('f') as handle._h: pass",
        "del other._gone",
        "setattr(other, '_hidden', 1)",
        "delattr(other, '_hidden')",
        "class A:\n    def f(self, other: 'A') -> None:\n        other._x = 1",
        "class A:\n    def f(self) -> None:\n        self.child._x = 1",
        "[0 for node._n in items]",
    ],
)
def test_checker_catches_a_planted_private_write(source: str) -> None:
    assert foreign_private_writes(source)


@pytest.mark.parametrize(
    "source",
    [
        "class A:\n    def f(self) -> None:\n        self._x = 1\n        self._y += 2",
        "class A:\n    @classmethod\n    def f(cls) -> None:\n        cls._count = 1",
        "document.snapshot = x",
        "x.__class__ = y",
        "setattr(other, 'public', 1)",
        "setattr(self, '_x', 1)",
        "value = other._x",
        "other._method()",
    ],
)
def test_checker_lets_own_and_public_attributes_pass(source: str) -> None:
    assert foreign_private_writes(source) == []


def test_checker_reports_line_and_target() -> None:
    assert foreign_private_writes("a = 1\ndocument._snapshot = a") == ["2: document._snapshot"]


def test_replace_call_is_found_through_any_receiver() -> None:
    assert private_calls("self.document._replace(x)\ny = a._replace", "_replace") == [1]


def test_helper_finds_violations(tmp_path: Path) -> None:
    sample = tmp_path / "m.py"
    sample.write_text("import os\nimport PySide6.QtWidgets\nfrom protobench.app import x\n")
    assert outside(imports_of(sample), ("protobench.domain",)) == [
        "PySide6.QtWidgets",
        "protobench.app",
        "protobench.app.x",
    ]
