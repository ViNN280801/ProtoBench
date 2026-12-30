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

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "protobench"
UI_DEPENDENCIES = (
    "protobench_core",
    "protobench_engine",
    "protobench_frames",
    "protobench_observation",
    "protobench_storage",
    "protobench_transports.devices",
    "protobench_transports.ethernet_settings",
    "protobench_transports.location",
    "protobench_transports.network",
    "protobench_transports.network_capabilities",
    "protobench_transports.ports",
    "protobench_transports.serial_capabilities",
    "protobench_transports.serial_settings",
    "protobench_transports.usb_settings",
)
UI_CORE = (*UI_DEPENDENCIES, "protobench_ui.domain", "protobench_ui.application")
LIBRARY_IMPORTS = {
    "protobench_ui": (
        *UI_DEPENDENCIES,
        "protobench_ui",
        "protobench_transports.backends.tcp.tls",
        "PySide6",
        "shiboken6",
    ),
    "protobench_core": ("protobench_core",),
    "protobench_frames": ("protobench_core", "protobench_frames"),
    "protobench_transports": ("protobench_core", "protobench_transports"),
    "protobench_observation": ("protobench_core", "protobench_frames", "protobench_observation"),
    "protobench_engine": (
        "protobench_core",
        "protobench_engine",
        "protobench_frames",
        "protobench_storage",
        "protobench_transports.clock",
        "protobench_transports.network",
        "protobench_transports.ports",
        "protobench_transports.simulator",
        "protobench_transports.transport",
    ),
    "protobench_storage": (
        "protobench_core",
        "protobench_frames",
        "protobench_storage",
        "protobench_transports.ethernet_settings",
        "protobench_transports.loopback",
        "protobench_transports.network",
        "protobench_transports.serial_settings",
        "protobench_transports.simulator",
        "protobench_transports.usb_settings",
    ),
}
LIBRARIES = {
    name: ROOT / "packages" / name.removeprefix("protobench_") / "src" / name
    for name in LIBRARY_IMPORTS
}
UI = LIBRARIES["protobench_ui"]
HEADLESS = tuple(name for name in LIBRARIES if name != "protobench_ui")
UI_LOADERS = {"pyqtgraph", "pyqtgraph.exporters", "numpy", "psutil", "yaml", "regex"}
STDLIB = sys.stdlib_module_names
DRIVERS = LIBRARIES["protobench_transports"] / "backends/drivers.py"
DRIVER_MODULES = {"hid", "libusb_package", "serial", "usb"}

# mutmut rewrites the sources in mutants/ with imports of its trampoline.
pytestmark = pytest.mark.skipif("mutants" in SRC.parts, reason="mutated copy of the sources")


def imports_of(path: Path, *, dynamic: bool = False) -> list[str]:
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
        elif dynamic and isinstance(node, ast.Call):
            name = _dynamic_import(node)
            if (
                (path == DRIVERS and name in DRIVER_MODULES)
                or (path == UI / "lazy.py" and name in UI_LOADERS)
            ) and _in_function_body(tree, node):
                continue
            if name is not None:
                names.append(name)
    return names


def _in_function_body(tree: ast.Module, call: ast.Call) -> bool:
    """Exclude module-level calls, decorators and default argument expressions."""
    return any(
        call in ast.walk(statement)
        for function in tree.body
        if isinstance(function, ast.FunctionDef)
        for statement in function.body
    )


def _dynamic_import(node: ast.Call) -> str | None:
    """Libraries must not hide a dependency behind a runtime module lookup."""
    call = node.func
    if (isinstance(call, ast.Name) and call.id in ("__import__", "import_module")) or (
        isinstance(call, ast.Attribute) and call.attr == "import_module"
    ):
        assert node.args
        name = node.args[0]
        assert isinstance(name, ast.Constant) and isinstance(name.value, str)
        return name.value
    return None


def modules(layer: str) -> list[Path]:
    root = LIBRARIES.get(layer, SRC / layer)
    return sorted(root.rglob("*.py"))


def all_modules() -> list[Path]:
    return [path for layer in ("", *LIBRARIES) for path in modules(layer)]


def outside(names: list[str], allowed: tuple[str, ...]) -> list[str]:
    def ok(name: str) -> bool:
        root = name.split(".", 1)[0]
        return root in STDLIB or any(name == a or name.startswith(a + ".") for a in allowed)

    return sorted({n for n in names if not ok(n)})


@pytest.mark.parametrize(
    ("layer", "allowed"),
    [
        *LIBRARY_IMPORTS.items(),
        ("domain", ("protobench.domain", "protobench_ui.domain", *HEADLESS)),
        ("application", ("protobench.domain", "protobench.application", *UI_CORE, *HEADLESS)),
        (
            "presentation/viewmodels",
            (
                "protobench.domain",
                "protobench.application",
                "protobench_ui.presentation.viewmodels",
            ),
        ),
    ],
)
def test_layers_import_only_their_declared_dependencies(
    layer: str, allowed: tuple[str, ...]
) -> None:
    files = modules(layer)
    assert files
    if layer in LIBRARIES:
        assert LIBRARIES[layer] / "__init__.py" in files
        assert any(path.name != "__init__.py" for path in files)
    for path in files:
        assert outside(imports_of(path, dynamic=layer in LIBRARIES), allowed) == [], path


@pytest.mark.parametrize(
    ("package", "forbidden"),
    [
        ("protobench_core", "protobench_ui"),
        ("protobench_frames", "protobench_ui"),
        ("protobench_transports", "protobench_ui"),
        ("protobench_observation", "protobench_ui"),
        ("protobench_storage", "protobench_ui"),
        ("protobench_engine", "protobench_ui"),
        ("protobench_ui", "protobench.application"),
        ("protobench_ui", "protobench.app"),
        ("protobench_ui", "protobench.infrastructure"),
        ("protobench_ui", "protobench_transports.backends.drivers"),
        ("protobench_core", "protobench_frames"),
        ("protobench_frames", "protobench.domain"),
        ("protobench_frames", "PySide6.QtCore"),
        ("protobench_core", "serial"),
        ("protobench_core", "protobench_transports"),
        ("protobench_frames", "protobench_transports"),
        ("protobench_transports", "protobench_frames"),
        ("protobench_transports", "protobench.domain"),
        ("protobench_transports", "serial"),
        ("protobench_transports", "PySide6.QtCore"),
        ("protobench_core", "protobench_observation"),
        ("protobench_frames", "protobench_observation"),
        ("protobench_transports", "protobench_observation"),
        ("protobench_observation", "protobench_transports"),
        ("protobench_observation", "protobench.domain"),
        ("protobench_observation", "PySide6.QtCore"),
        ("protobench_core", "protobench_storage"),
        ("protobench_frames", "protobench_storage"),
        ("protobench_transports", "protobench_storage"),
        ("protobench_observation", "protobench_storage"),
        ("protobench_storage", "protobench_observation"),
        ("protobench_storage", "protobench.domain"),
        ("protobench_storage", "PySide6.QtCore"),
        ("protobench_storage", "protobench_transports.backends.drivers"),
        ("protobench_storage", "serial"),
        ("protobench_storage", "yaml"),
        ("protobench_storage", "regex"),
        ("protobench_core", "protobench_engine"),
        ("protobench_frames", "protobench_engine"),
        ("protobench_transports", "protobench_engine"),
        ("protobench_observation", "protobench_engine"),
        ("protobench_storage", "protobench_engine"),
        ("protobench_engine", "protobench_observation"),
        ("protobench_engine", "protobench.application"),
        ("protobench_engine", "PySide6.QtCore"),
        ("protobench_engine", "protobench_transports.backends.drivers"),
        ("protobench_engine", "serial"),
    ],
)
def test_library_rule_catches_lazy_back_edges(tmp_path: Path, package: str, forbidden: str) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(f"def load():\n    import {forbidden}\n", encoding="utf-8")
    assert outside(imports_of(sample), LIBRARY_IMPORTS[package]) == [forbidden]


@pytest.mark.parametrize(
    "package", ["protobench_frames", "protobench_storage", "protobench_engine", "protobench_ui"]
)
@pytest.mark.parametrize(
    "call",
    [
        "__import__('protobench.app')",
        "importlib.import_module('serial')",
        "import_module('protobench_transports.backends.drivers')",
        "import_module('yaml')",
        "import_module('regex')",
    ],
)
def test_library_rule_checks_dynamic_module_names(tmp_path: Path, package: str, call: str) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(f"def load():\n    return {call}\n", encoding="utf-8")
    assert outside(imports_of(sample, dynamic=True), LIBRARY_IMPORTS[package])


@pytest.mark.parametrize(
    ("source", "denied"),
    [
        ("def load():\n    return import_module('serial')", []),
        ("def load():\n    return import_module('numpy')", ["numpy"]),
        ("def load():\n    import serial", ["serial"]),
        ("def load(driver=import_module('serial')):\n    pass", ["serial"]),
        ("driver = import_module('serial')", ["serial"]),
    ],
)
def test_only_driver_loaders_may_resolve_optional_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str, denied: list[str]
) -> None:
    sample = tmp_path / "drivers.py"
    sample.write_text(source, encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "DRIVERS", sample)
    allowed = LIBRARY_IMPORTS["protobench_transports"]
    assert outside(imports_of(sample, dynamic=True), allowed) == denied


@pytest.mark.parametrize(
    ("layer", "allowed"),
    [
        ("domain", ("protobench_ui.domain", "protobench_core", "protobench_frames")),
        ("application", UI_CORE),
        ("presentation/viewmodels", UI_CORE),
        ("infrastructure", (*UI_CORE, "protobench_ui.infrastructure", "PySide6.QtCore")),
    ],
)
def test_embedded_editor_layers_keep_their_own_boundaries(
    layer: str, allowed: tuple[str, ...]
) -> None:
    files = sorted((UI / layer).rglob("*.py"))
    assert any(path.name != "__init__.py" for path in files)
    for path in files:
        assert outside(imports_of(path, dynamic=True), allowed) == [], path


def test_infrastructure_imports_only_qtcore_of_qt() -> None:
    allowed = (
        "protobench.domain",
        "protobench.application",
        "protobench.infrastructure",
        "protobench_ui.infrastructure",
        "protobench_transports",
        "protobench_observation",
        "protobench_storage",
        "protobench_engine",
    )
    for path in modules("infrastructure"):
        names = imports_of(path)
        qt = [n for n in names if n.split(".")[0] in ("PySide6", "shiboken6")]
        assert all(n == "PySide6.QtCore" or n.startswith("PySide6.QtCore.") for n in qt), path
        assert outside([n for n in names if n not in qt], allowed) == [], path


def test_presentation_never_imports_infrastructure() -> None:
    forbidden = ("protobench.infrastructure", "protobench_ui.infrastructure")
    for path in [*modules("presentation"), *(UI / "presentation").rglob("*.py")]:
        assert not [n for n in imports_of(path, dynamic=True) if n.startswith(forbidden)], path


def test_only_lazy_module_imports_heavy_libraries() -> None:
    for path in all_modules():
        if path == SRC / "lazy.py":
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
        str(path.relative_to(ROOT)): found
        for layer in ("domain", "application", "presentation", *LIBRARIES)
        for path in modules(layer)
        if (found := foreign_private_writes(path.read_text(encoding="utf-8")))
    }
    assert offenders == {}


def test_only_edits_replaces_a_document_snapshot() -> None:
    offenders = [
        path
        for path in all_modules()
        if path != UI / "application/edits.py"
        and private_calls(path.read_text(encoding="utf-8"), "_replace")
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
