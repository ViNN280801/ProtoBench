"""Worker adapters for USB transfers and HID reports."""

from protobench.infrastructure.transports.usb.base import UsbError
from protobench.infrastructure.transports.usb.generic import UsbBackend
from protobench.infrastructure.transports.usb.hid import HidBackend

__all__ = ["UsbBackend", "HidBackend", "UsbError"]
