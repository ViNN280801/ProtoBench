"""The packager names every library the program loads through ``protobench.lazy``.

PyInstaller follows ``import`` statements only; a module loaded by ``importlib`` is left out
of the build unless it is a hidden import, and the program then reports a missing library.
"""

from __future__ import annotations

import importlib

from protobench.lazy import LAZY_MODULES
from protobench_ui.lazy import LAZY_MODULES as UI_LAZY_MODULES

# buildtools is not on the type checkers' path; the tests run from the root.
_package = importlib.import_module("buildtools.package")
HIDDEN_IMPORTS: tuple[str, ...] = _package.HIDDEN_IMPORTS
HIDDEN_IMPORTS_NOT_LINUX: tuple[str, ...] = _package.HIDDEN_IMPORTS_NOT_LINUX
NOT_SHIPPED_YET: tuple[str, ...] = _package.NOT_SHIPPED_YET


def test_every_shipped_lazy_module_is_a_hidden_import() -> None:
    roots = {m.split(".")[0] for m in (*HIDDEN_IMPORTS, *HIDDEN_IMPORTS_NOT_LINUX)}
    assert set(LAZY_MODULES) - set(NOT_SHIPPED_YET) <= roots
    assert set(UI_LAZY_MODULES) <= roots
    assert "pyqtgraph.exporters" in HIDDEN_IMPORTS


def test_protocol_and_discovery_imports_on_linux() -> None:
    assert {m.split(".")[0] for m in HIDDEN_IMPORTS} == {
        "serial",
        "psutil",
        "regex",
        "yaml",
        "usb",
        "libusb_package",
        "pyqtgraph",
        "numpy",
    }
    assert "usb.backend.libusb1" in HIDDEN_IMPORTS
    assert HIDDEN_IMPORTS_NOT_LINUX == ("hid",)


def test_pinned_usb_binary_packaging() -> None:
    from pathlib import Path
    import tomllib

    root = Path(__file__).resolve().parents[2]
    data = tomllib.loads((_package.RESOURCES / "licences.toml").read_text("utf-8"))
    libusb = next(record for record in data["component"] if record["id"] == "libusb")
    assert libusb["licence"] == "LGPL-2.1-or-later"
    for ext in ("dll", "dylib", "so*"):
        assert "_internal/libusb_package/libusb-1.0." + ext in libusb["files"]
    for name in ("usb", "libusb_package"):
        assert (root / "buildtools" / "hooks" / f"hook-{name}.py").is_file()
