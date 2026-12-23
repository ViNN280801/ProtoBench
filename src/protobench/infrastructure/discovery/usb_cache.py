"""Optional, read-only USB metadata from the OS registry. No USB handles."""

from __future__ import annotations

import ctypes as c
import re
import sys
from dataclasses import dataclass
from typing import Any

from protobench.domain.devices import clean_text


@dataclass(frozen=True, slots=True)
class UsbStrings:
    vid: int
    pid: int
    manufacturer: str
    product: str
    serial: str
    source: str
    driver: str = ""


# A child of a composite device (&MI_nn) identifies an interface, not a
# physical device. Instances with '&' encode topology instead of a serial.
_INSTANCE = re.compile(r"USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})\\([^\\]+)", re.I)


class _Device(c.Structure):
    _fields_ = [
        ("size", c.c_uint32),
        ("guid", c.c_ubyte * 16),
        ("instance", c.c_uint32),
        ("reserved", c.c_void_p),
    ]


def setup_snapshot(api: Any) -> tuple[UsbStrings, ...]:
    ptr = c.c_void_p
    api.SetupDiGetClassDevsW.restype = ptr
    api.SetupDiGetClassDevsW.argtypes = [ptr, c.c_wchar_p, ptr, c.c_uint32]
    api.SetupDiEnumDeviceInfo.argtypes = [ptr, c.c_uint32, ptr]
    api.SetupDiGetDeviceInstanceIdW.argtypes = [ptr, ptr, ptr, c.c_uint32, ptr]
    api.SetupDiGetDeviceRegistryPropertyW.argtypes = [
        ptr,
        ptr,
        c.c_uint32,
        ptr,
        ptr,
        c.c_uint32,
        ptr,
    ]
    api.SetupDiDestroyDeviceInfoList.argtypes = [ptr]
    # DIGCF_PRESENT | DIGCF_ALLCLASSES
    handle = api.SetupDiGetClassDevsW(None, "USB", None, 0x12)
    if handle in (None, ptr(-1).value):
        return ()
    device = _Device(c.sizeof(_Device))

    def prop(index: int) -> str:
        buf = c.create_unicode_buffer(1024)
        if api.SetupDiGetDeviceRegistryPropertyW(
            handle, c.byref(device), index, None, buf, c.sizeof(buf), None
        ):
            return clean_text(buf.value)
        return ""

    records: list[UsbStrings] = []
    try:
        for index in range(65536):
            if not api.SetupDiEnumDeviceInfo(handle, index, c.byref(device)):
                # ERROR_NO_MORE_ITEMS. Discard partial snapshots on other errors.
                return tuple(records) if getattr(c, "get_last_error", lambda: 259)() == 259 else ()
            buf = c.create_unicode_buffer(512)
            if not api.SetupDiGetDeviceInstanceIdW(handle, c.byref(device), buf, len(buf), None):
                return ()
            if match := _INSTANCE.fullmatch(buf.value):
                vid, pid, instance = match.groups()
                serial = "" if "&" in instance else instance
                # SPDRP_MFG, SPDRP_DEVICEDESC and SPDRP_SERVICE
                records.append(
                    UsbStrings(
                        int(vid, 16), int(pid, 16), prop(11), prop(0), serial, "SetupAPI", prop(4)
                    )
                )
    finally:
        api.SetupDiDestroyDeviceInfoList(handle)
    return ()


_UTF8 = 0x08000100


def _property(io: Any, cf: Any, entry: int, key: bytes) -> str | int:
    name = cf.CFStringCreateWithCString(None, key, _UTF8)
    if not name:
        return ""
    try:
        value = io.IORegistryEntryCreateCFProperty(entry, name, None, 0)
    finally:
        cf.CFRelease(name)
    if not value:
        return ""
    try:
        kind = cf.CFGetTypeID(value)
        if kind == cf.CFNumberGetTypeID():
            number = c.c_int32()
            if cf.CFNumberGetValue(value, 3, c.byref(number)):  # kCFNumberSInt32Type
                return number.value
        if kind == cf.CFStringGetTypeID():
            buf = c.create_string_buffer(2048)
            if cf.CFStringGetCString(value, buf, len(buf), _UTF8):
                return buf.value.decode("utf-8", "replace")
        return ""
    finally:
        cf.CFRelease(value)


def iokit_snapshot(io: Any, cf: Any) -> tuple[UsbStrings, ...]:
    ptr = c.c_void_p
    io.IOServiceMatching.restype = ptr
    io.IOServiceGetMatchingServices.argtypes = [c.c_uint32, ptr, ptr]
    io.IORegistryEntryCreateCFProperty.argtypes = [c.c_uint32, ptr, ptr, c.c_uint32]
    io.IORegistryEntryCreateCFProperty.restype = ptr
    cf.CFStringCreateWithCString.argtypes = [ptr, c.c_char_p, c.c_uint32]
    cf.CFStringCreateWithCString.restype = ptr
    cf.CFGetTypeID.argtypes = [ptr]
    cf.CFNumberGetValue.argtypes = [ptr, c.c_long, ptr]
    cf.CFNumberGetValue.restype = c.c_bool
    cf.CFStringGetCString.argtypes = [ptr, ptr, c.c_long, c.c_uint32]
    cf.CFStringGetCString.restype = c.c_bool
    cf.CFRelease.argtypes = [ptr]
    cf.CFRelease.restype = None
    iterator = c.c_uint32()
    match = io.IOServiceMatching(b"IOUSBHostDevice")
    if not match or io.IOServiceGetMatchingServices(0, match, c.byref(iterator)):
        return ()
    result: list[UsbStrings] = []
    try:
        while entry := io.IOIteratorNext(iterator):
            try:
                vid = _property(io, cf, entry, b"idVendor")
                pid = _property(io, cf, entry, b"idProduct")
                if not isinstance(vid, int) or not isinstance(pid, int):
                    return ()
                result.append(
                    UsbStrings(
                        vid,
                        pid,
                        clean_text(_property(io, cf, entry, b"USB Vendor Name")),
                        clean_text(_property(io, cf, entry, b"USB Product Name")),
                        str(_property(io, cf, entry, b"USB Serial Number")),
                        "IOKit",
                    )
                )
            finally:
                io.IOObjectRelease(entry)
        return tuple(result)
    finally:
        io.IOObjectRelease(iterator)


def cached_strings(platform: str) -> tuple[UsbStrings, ...]:
    if platform != sys.platform:
        return ()
    try:
        if platform == "win32":
            loader = vars(c)["WinDLL"]
            return setup_snapshot(loader("setupapi.dll", use_last_error=True, winmode=0x800))
        if platform == "darwin":
            root = "/System/Library/Frameworks/"
            return iokit_snapshot(
                c.CDLL(root + "IOKit.framework/IOKit"),
                c.CDLL(root + "CoreFoundation.framework/CoreFoundation"),
            )
    except (AttributeError, KeyError, OSError, ValueError):
        return ()
    return ()
