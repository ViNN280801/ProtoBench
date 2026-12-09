"""The packager names every library the program loads through ``protobench.lazy``.

PyInstaller follows ``import`` statements only; a module loaded by ``importlib`` is left out
of the build unless it is a hidden import, and the program then reports a missing library.
"""

from __future__ import annotations

import importlib

from protobench.lazy import LAZY_MODULES

# buildtools is not on the type checkers' path; the tests run from the root.
_package = importlib.import_module("buildtools.package")
HIDDEN_IMPORTS: tuple[str, ...] = _package.HIDDEN_IMPORTS
HIDDEN_IMPORTS_NOT_LINUX: tuple[str, ...] = _package.HIDDEN_IMPORTS_NOT_LINUX

#: Lazy modules of later milestones that are not dependencies yet.
NOT_SHIPPED_YET = {"pyqtgraph", "numpy", "yaml"}


def test_every_shipped_lazy_module_is_a_hidden_import() -> None:
    roots = {m.split(".")[0] for m in (*HIDDEN_IMPORTS, *HIDDEN_IMPORTS_NOT_LINUX)}
    assert set(LAZY_MODULES) - NOT_SHIPPED_YET <= roots


def test_discovery_on_linux_needs_only_pyserial_and_psutil() -> None:
    assert {m.split(".")[0] for m in HIDDEN_IMPORTS} == {"serial", "psutil"}
