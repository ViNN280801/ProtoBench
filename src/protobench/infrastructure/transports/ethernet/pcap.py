"""Nonblocking Npcap / libpcap access with an explicit C ABI and trusted paths."""

from __future__ import annotations

import ctypes as c
import re
import sys
import time
from collections.abc import Callable
from typing import Any

from protobench.domain.devices import DeviceInfo
from protobench.domain.ethernet import MAX_FRAME
from protobench.infrastructure.discovery.windows_network import npcap_path
from protobench.infrastructure.transports.ethernet import EthernetError, rollback
from protobench.infrastructure.transports.native import TargetLease, run_native

_GUID = re.compile(r"\\Device\\NPF_\{[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\}")
_SIGNATURES = {
    "pcap_open_live": (c.c_void_p, [c.c_char_p, c.c_int, c.c_int, c.c_int, c.c_char_p]),
    "pcap_datalink": (c.c_int, [c.c_void_p]),
    "pcap_setnonblock": (c.c_int, [c.c_void_p, c.c_int, c.c_char_p]),
    "pcap_next_ex": (c.c_int, [c.c_void_p, c.POINTER(c.c_void_p), c.POINTER(c.c_void_p)]),
    "pcap_sendpacket": (c.c_int, [c.c_void_p, c.c_char_p, c.c_int]),
    "pcap_close": (None, [c.c_void_p]),
}


def _library(platform: str) -> c.CDLL:
    if platform != sys.platform:
        raise EthernetError("ethernet.error.platform", permanent=True)
    try:
        if platform == "win32":
            api = c.CDLL(str(npcap_path()), winmode=0x900)
        else:
            api = c.CDLL("/usr/lib/libpcap.A.dylib")
        for name, (result, args) in _SIGNATURES.items():
            func = getattr(api, name)
            func.argtypes = args
            func.restype = result
        return api
    except (OSError, AttributeError) as exc:
        key = "ethernet.error.driver" if platform == "win32" else "ethernet.error.darwin"
        raise EthernetError(key, permanent=True) from exc


class Pcap:
    def __init__(self, platform: str, info: DeviceInfo, promiscuous: bool, api: Any = None) -> None:
        name = info.open_target
        if platform == "win32":
            valid = bool(_GUID.fullmatch(name))
        elif platform == "darwin":
            valid = bool(re.fullmatch("[a-zA-Z]+[0-9]+", name))
        else:
            raise EthernetError("ethernet.error.platform", permanent=True)
        if not valid:
            raise EthernetError("ethernet.error.interface", permanent=True)
        self._api = api if api is not None else _library(platform)
        # timeval uses two 32-bit longs on Windows and 16 bytes on macOS LP64.
        self._offset = 8 if platform == "win32" else 16
        self.error = c.create_string_buffer(256)
        self._handle = self._api.pcap_open_live(
            name.encode(), MAX_FRAME, int(promiscuous), 10, self.error
        )
        if not self._handle:
            raise EthernetError("ethernet.error." + platform, permanent=True)
        try:
            if (
                self._api.pcap_datalink(self._handle) != 1
                or self._api.pcap_setnonblock(self._handle, 1, self.error) != 0
            ):
                raise EthernetError("ethernet.error.interface", permanent=True)
        except Exception:
            rollback(self.close)
            raise

    def receive(self, timeout: float) -> bytes | None:
        if not self._handle:
            raise EthernetError("ethernet.error.missing")
        header, body = c.c_void_p(), c.c_void_p()
        status = self._api.pcap_next_ex(self._handle, c.byref(header), c.byref(body))
        if status == 0:
            time.sleep(min(timeout, 0.002))
            return None
        if status != 1 or not header.value or not body.value:
            raise EthernetError("ethernet.error.read")
        size, original = (c.c_uint32 * 2).from_address(header.value + self._offset)
        if size != original or size > MAX_FRAME:
            raise EthernetError("ethernet.error.read")
        return c.string_at(body, size)

    def send(
        self, frame: bytes, timeout: float, cancelled: Callable[[], bool] = lambda: False
    ) -> int:
        return self.send_until(frame, time.monotonic() + timeout, cancelled, lambda: None)

    def send_until(
        self,
        frame: bytes,
        deadline: float,
        cancelled: Callable[[], bool],
        take_lease: Callable[[], TargetLease | None],
    ) -> int:
        # Nonblocking capture does not bound injection. Transfer the handle
        # and target reservation together if the native call is abandoned.
        handle = self._handle
        if not handle:
            raise EthernetError("ethernet.error.missing")

        def inject() -> int:
            return int(self._api.pcap_sendpacket(handle, frame, len(frame)))

        def abandon() -> Callable[[], None]:
            self._handle = None
            lease = take_lease()

            def finalize() -> None:
                self._api.pcap_close(handle)
                if lease is not None:
                    lease.release()

            return finalize

        if run_native(inject, deadline, cancelled, abandon, "ethernet.error.uncertain") != 0:
            raise EthernetError("ethernet.error.write")
        return len(frame)

    def close(self) -> None:
        handle, self._handle = self._handle, None
        if handle:
            self._api.pcap_close(handle)
