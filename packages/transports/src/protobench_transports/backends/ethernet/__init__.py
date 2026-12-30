"""Worker-owned connection to one explicitly selected Ethernet device."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from threading import Event
from typing import Protocol

from protobench_transports.ports import WriteNotStarted
from protobench_transports.backends.native import TargetLease, claim_target
from protobench_transports.devices import (
    ChannelKind,
    DeviceInfo,
    DeviceKey,
    ScanResult,
    normalise_mac,
)
from protobench_transports.ethernet_settings import (
    EthernetSettings,
    decode_frame,
    encode_frame,
    interface_error,
)
from protobench_transports.network import NetworkError, RequestError
from protobench_transports.transport import Chunk, ControlOp


class EthernetError(NetworkError):
    """A translated error. Never expose driver strings to the GUI."""


class RollbackError(EthernetError):
    """A partially constructed driver may still own the target."""


def rollback(close: Callable[[], None]) -> None:
    try:
        close()
    except Exception as exc:
        raise RollbackError("ethernet.error.cleanup", permanent=True) from exc


class Driver(Protocol):
    def send(self, frame: bytes, timeout: float) -> int: ...
    def receive(self, timeout: float) -> bytes | None: ...
    def close(self) -> None: ...


def _open(platform: str, info: DeviceInfo, promiscuous: bool) -> Driver:
    if platform != sys.platform:
        raise EthernetError("ethernet.error.platform", permanent=True)
    if platform == "linux":
        from protobench_transports.backends.ethernet.linux import Packet

        return Packet(info, promiscuous)
    from protobench_transports.backends.ethernet.pcap import Pcap

    return Pcap(platform, info, promiscuous)


class EthernetBackend:
    datagram = True

    def __init__(
        self,
        value: EthernetSettings,
        info: DeviceInfo,
        key: DeviceKey | None,
        scan: Callable[[], ScanResult],
        platform: str,
        factory: Callable[[str, DeviceInfo, bool], Driver] = _open,
    ) -> None:
        self._value = value
        self._info = info
        self._key = key
        self._scan = scan
        self._platform = platform
        self._factory = factory
        self._driver: Driver | None = None
        self._lease: TargetLease | None = None
        self._cancelled = Event()
        self._local = ""
        self._mtu = 0
        self._tx = b""

    def _selected(self, result: ScanResult) -> DeviceInfo:
        matches = [
            d for d in result.devices if d.kind == ChannelKind.ETHERNET and self._key in d.keys
        ]
        if (
            result.errors
            or len(matches) != 1
            or self._key is None
            or self._key not in self._info.keys
            or self._key.tier not in ("mac", "os_id")
            or matches[0].prop("mac") != self._info.prop("mac")
        ):
            raise EthernetError("ethernet.error.missing", permanent=bool(matches))
        info = matches[0]
        reason = interface_error(info, self._platform)
        if reason:
            raise EthernetError(reason, permanent=reason != "ethernet.error.interface")
        return info

    def _check_cancelled(self) -> None:
        if self._cancelled.is_set():
            raise EthernetError("ethernet.error.missing")

    def open(self) -> None:
        self._check_cancelled()
        if reason := self._value.error():
            raise EthernetError(reason, permanent=True)
        scan = self._scan()
        info = self._selected(scan)
        self._local = normalise_mac(info.prop("mac"))
        if reason := self._value.error(self._local):
            raise EthernetError(reason, permanent=True)
        mtu = info.prop("mtu")
        self._mtu = min(65535, int(mtu)) if mtu.isdecimal() else 1500
        self._check_cancelled()
        lease = claim_target(info, scan)
        if lease is None:
            raise EthernetError("ethernet.error.busy", permanent=True)
        self._lease = lease
        try:
            self._check_cancelled()
            self._driver = self._acquire(info)
            # A rename or replacement during native open cannot redirect a session.
            self._check_cancelled()
            if (
                self._selected(self._scan()).open_target != info.open_target
                or self._cancelled.is_set()
            ):
                raise EthernetError("ethernet.error.missing")
        except RollbackError:
            # Construction acquired a handle but never returned a driver.
            # Keep its reservation even if the worker repeats close().
            self._take_lease()
            raise
        except Exception:
            self.close()
            raise

    def _acquire(self, info: DeviceInfo) -> Driver:
        try:
            return self._factory(self._platform, info, self._value.promiscuous)
        except PermissionError as exc:
            raise EthernetError("ethernet.error." + self._platform, permanent=True) from exc
        except OSError as exc:
            raise EthernetError("ethernet.error.interface") from exc

    def endpoints(self) -> tuple[str, str]:
        return self._value.source or self._local, self._value.destination

    def transmitted_frame(self) -> bytes:
        return self._tx

    def write(self, data: bytes, timeout_s: float) -> int:
        self._check_cancelled()
        return self.write_interruptible(data, timeout_s, self._cancelled.is_set)

    def write_interruptible(
        self, data: bytes, timeout_s: float, cancelled: Callable[[], bool]
    ) -> int:
        deadline = time.monotonic() + min(timeout_s, 0.5)
        if len(data) > self._mtu:
            raise RequestError("ethernet.error.mtu")
        driver = self._driver
        if driver is None:
            raise EthernetError("ethernet.error.missing")

        def stopped() -> bool:
            return self._cancelled.is_set() or cancelled()

        if stopped():
            raise WriteNotStarted(cancelled=True)

        from protobench_transports.backends.ethernet.linux import Packet
        from protobench_transports.backends.ethernet.pcap import Pcap

        frame = encode_frame(self._value, self._local, data)
        if (stop := stopped()) or time.monotonic() >= deadline:
            raise WriteNotStarted(cancelled=stop)
        try:
            if isinstance(driver, Pcap):
                accepted = driver.send_until(frame, deadline, stopped, self._take_lease)
            elif isinstance(driver, Packet):
                accepted = driver.send_until(frame, deadline, stopped)
            else:
                accepted = driver.send(frame, min(timeout_s, 0.5))
            if accepted != len(frame):
                raise EthernetError("ethernet.error.write")
        except OSError as exc:
            raise EthernetError("ethernet.error.write") from exc
        self._tx = frame
        return len(data)

    def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
        end = time.monotonic() + timeout_s
        while self._driver and not self._cancelled.is_set():
            try:
                frame = self._driver.receive(max(0.0, end - time.monotonic()))
            except OSError as exc:
                raise EthernetError("ethernet.error.read") from exc
            if frame is None:
                break
            data = decode_frame(self._value, frame, self._local)
            if data is not None:
                if len(data) > max_bytes:
                    raise EthernetError("ethernet.error.read")
                return Chunk(data, peer=self._value.peer, wire=frame, local=frame[:6].hex(":"))
            if time.monotonic() >= end:
                break
        return None

    def cancel(self) -> None:
        self._cancelled.set()

    def control(self, op: ControlOp) -> None:
        pass

    def _take_lease(self) -> TargetLease | None:
        lease, self._lease = self._lease, None
        return lease

    def close(self) -> None:
        driver, self._driver = self._driver, None
        lease = self._take_lease()
        if driver is not None:
            driver.close()
        if lease is not None:
            lease.release()
