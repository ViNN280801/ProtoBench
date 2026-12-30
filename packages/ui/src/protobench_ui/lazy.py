"""Heavy dependencies are loaded only for the operation that needs them."""

from importlib import import_module
from types import ModuleType

LAZY_MODULES = ("pyqtgraph", "numpy", "psutil", "yaml", "regex")


def pyqtgraph() -> ModuleType:
    return import_module("pyqtgraph")


def exporters() -> ModuleType:
    return import_module("pyqtgraph.exporters")


def numpy() -> ModuleType:
    return import_module("numpy")


def psutil() -> ModuleType:
    return import_module("psutil")


def load(name: str) -> ModuleType:
    """Resolve only the document codec dependencies requested by storage."""
    if name == "yaml":
        return import_module("yaml")
    if name == "regex":
        return import_module("regex")
    raise ValueError(f"{name!r} is not a document codec dependency")
