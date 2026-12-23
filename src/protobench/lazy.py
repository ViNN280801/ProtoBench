"""The only place that imports heavy modules (product spec 14.3, architecture section 9).

Nothing in :data:`LAZY_MODULES` may be imported before the main window paints; a test checks
``sys.modules`` after the first paint, and the packager reads the list (Nuitka drops imports
hidden behind ``TYPE_CHECKING``). The libraries join with the milestones that use them.

:func:`load` imports by name, so PyInstaller does not see these modules: the build must list
them as hidden imports (``buildtools.package.HIDDEN_IMPORTS``), and
``buildtools.package.check_lazy_modules`` fails the build when a module of this list has no
hidden import or a hidden import is missing from the built program.
"""

from __future__ import annotations

import importlib
from types import ModuleType

LAZY_MODULES: tuple[str, ...] = (
    "pyqtgraph",
    "numpy",
    "usb",
    "hid",
    "yaml",
    "libusb_package",
    "serial",
    "psutil",
    "regex",
)


def load(name: str) -> ModuleType:
    """Import ``name`` on first use; only names of :data:`LAZY_MODULES` are allowed."""
    if name not in LAZY_MODULES:
        raise ValueError(f"{name!r} is not a lazy module")
    return importlib.import_module(name)


def pyqtgraph() -> ModuleType:
    """pyqtgraph (plots, M5)."""
    return load("pyqtgraph")


def numpy() -> ModuleType:
    """NumPy (plots, M5)."""
    return load("numpy")


def usb() -> ModuleType:
    """pyusb (USB, M6)."""
    return load("usb")


def hid() -> ModuleType:
    """hidapi (USB HID, M6)."""
    return load("hid")


def libusb_package() -> ModuleType:
    """libusb-package: the bundled libusb library for pyusb."""
    return load("libusb_package")


def yaml() -> ModuleType:
    """PyYAML (protocol import and export, M2)."""
    return load("yaml")


def serial() -> ModuleType:
    """pyserial (serial ports: discovery, M1)."""
    return load("serial")


def serial_list_ports() -> ModuleType:
    """``serial.tools.list_ports`` of pyserial (the serial port enumerator)."""
    serial()
    return importlib.import_module("serial.tools.list_ports")


def psutil() -> ModuleType:
    """psutil (network interfaces: discovery)."""
    return load("psutil")


def regex() -> ModuleType:
    """Bounded regular expressions for receive framing."""
    return load("regex")
