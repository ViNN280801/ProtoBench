"""Linux hidraw I/O without libusb enumeration or kernel-driver detachment."""

from __future__ import annotations

import os
import re
import select
import struct
import sys
from typing import cast

from protobench.domain.devices import DeviceInfo
from protobench.infrastructure.transports.usb.base import UsbError


def _ioctl(fd: int, code: int, data: bytearray) -> int:
    from importlib import import_module

    ioctl = import_module("fcntl").ioctl

    return cast(int, ioctl(fd, code, data, True))


class Hidraw:
    """The subset of hidapi operations needed for a single USB HID session."""

    def __init__(self, info: DeviceInfo) -> None:
        platform: str = sys.platform
        if platform != "linux" or not re.fullmatch(r"/dev/hidraw[0-9]+", info.open_target):
            raise UsbError("usb.error.platform")
        self.fd = os.open(
            info.open_target, os.O_RDWR | vars(os)["O_NONBLOCK"] | vars(os)["O_NOFOLLOW"]
        )
        try:
            raw = bytearray(8)
            _ioctl(self.fd, 0x80084803, raw)  # HIDIOCGRAWINFO (linux/hidraw.h)
            _, vid, pid = struct.unpack("=IHH", raw)
            if (f"{vid:04x}", f"{pid:04x}") != (info.prop("vid"), info.prop("pid")):
                raise UsbError("usb.error.missing")
        except Exception:
            self.close()
            raise

    def read(self, size: int, wait_ms: int) -> bytes:
        if not select.select([self.fd], [], [], wait_ms / 1000)[0]:
            return b""
        try:
            data = os.read(self.fd, size)
        except BlockingIOError:
            return b""
        if not data:
            raise UsbError("usb.error.missing", permanent=False)
        return data

    def write(self, data: bytes) -> int:
        return os.write(self.fd, data)

    def send_feature_report(self, data: bytes) -> int:
        # HIDIOCSFEATURE and HIDIOCGFEATURE use _IOWR with the full report size.
        return _ioctl(self.fd, 0xC0004806 | len(data) << 16, bytearray(data))

    def get_feature_report(self, report_id: int, size: int) -> bytes:
        data = bytearray(size)
        data[0] = report_id
        count = _ioctl(self.fd, 0xC0004807 | size << 16, data)
        return bytes(data[:count])

    def close(self) -> None:
        os.close(self.fd)
