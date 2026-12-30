"""Default loaders for optional drivers. Adapters call them only while opening."""

import importlib
from collections.abc import Callable
from types import ModuleType
from typing import Any


def load_serial() -> ModuleType:
    return importlib.import_module("serial")


def load_usb() -> ModuleType:
    return importlib.import_module("usb")


def load_hid() -> ModuleType:
    return importlib.import_module("hid")


def _load_libusb() -> ModuleType:
    return importlib.import_module("libusb_package")


def bundled_libusb(load: Callable[[], ModuleType] = _load_libusb) -> object:
    """Require the bundled library before asking PyUSB for its backend."""
    module: Any = load()
    if module.get_library_path() is None:
        raise ImportError("libusb")
    backend: object | None = module.get_libusb1_backend()
    if backend is None:
        raise ImportError("libusb")
    return backend
