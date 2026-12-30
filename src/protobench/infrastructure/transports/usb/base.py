"""Compatibility imports for :mod:`protobench_transports.backends.usb.base`."""

from protobench_transports.backends.usb.base import (
    UsbError as UsbError,
    PartialUsbWrite as PartialUsbWrite,
    timeout_ms as timeout_ms,
    timed_out as timed_out,
    DeviceBackend as DeviceBackend,
)
