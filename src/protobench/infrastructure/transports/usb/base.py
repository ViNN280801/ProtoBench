"""Shared rules for reconnects, short reads, cancellation and translated driver errors."""

from __future__ import annotations

import errno
import math
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from concurrent.futures import Future
from threading import Event, Thread

from protobench.application.transport.channel_state import UsbLocation
from protobench.application.transport.ports import UncertainWrite, WriteNotStarted
from protobench.infrastructure.transports.native import TargetLease, claim_target
from protobench.domain.devices import DeviceInfo, DeviceKey, ScanResult
from protobench.domain.usb import match_usb_device
from protobench.domain.network import RequestError
from protobench.domain.transport import Chunk, ControlOp


class UsbError(OSError):
    def __init__(self, message_key: str, *, permanent: bool = True) -> None:
        super().__init__(message_key)
        self.message_key = message_key
        self.permanent = permanent


class PartialUsbWrite(UsbError):
    def __init__(self, accepted: bytes) -> None:
        super().__init__("usb.error.partial")
        self._accepted = accepted

    def accepted_prefix(self) -> bytes:
        return self._accepted


def timeout_ms(seconds: float, cap: int) -> int:
    """Both native libraries interpret zero specially. Never request an infinite wait."""
    return max(1, math.ceil(min(seconds, cap / 1000) * 1000))


def timed_out(exc: Exception) -> bool:
    return (
        isinstance(exc, TimeoutError)
        or getattr(exc, "errno", None) == errno.ETIMEDOUT
        or getattr(exc, "backend_error_code", None) == -7
    )


class DeviceBackend:
    def __init__(
        self,
        selected: DeviceInfo,
        scan: Callable[[], ScanResult],
        platform: str,
        key: DeviceKey | None,
        location: UsbLocation | None = None,
    ) -> None:
        self._selected = selected
        self._location = location or UsbLocation.for_device(selected, key)
        self._scan = scan
        self.key = key
        self.platform = platform
        self.cancelled = Event()
        self.reply: Chunk | None = None

        self.lease: TargetLease | None = None
        self._opened: DeviceInfo | None = None
        self._presence: Future[ScanResult] | None = None
        self._next_scan = 0.0

    def allow_reconnect(self) -> bool:
        return self.key is not None and self.key.tier in ("serial", "location")

    def resolve(self, *, claim: bool = False) -> DeviceInfo:
        """Resolve again on every open. Never follow an ambiguous or recycled target."""
        self.check()
        if self.platform not in ("linux", "win32", "darwin"):
            raise UsbError("usb.error.platform")
        expected = self._selected
        result = self._scan()
        self.check()
        selected = self._match(expected, result)
        if claim:
            lease = claim_target(selected, result, platform=self.platform, location=self._location)
            if lease is None:
                raise UsbError("usb.error.busy")
            self.lease = lease
        self._opened = self._selected = selected
        self._next_scan = time.monotonic() + 0.5
        return selected

    def take_lease(self) -> TargetLease | None:
        # Detach before close. A failed native close must not allow a later
        # idempotent close to release the outstanding reservation.
        lease, self.lease = self.lease, None
        return lease

    def _match(self, expected: DeviceInfo, result: ScanResult) -> DeviceInfo:
        if result.errors:
            raise UsbError(result.errors[0])
        # The panel selected the unique tier. A duplicated serial must
        # never supersede a location, even if only its sibling remains.
        key = self.key
        if key and key not in expected.keys:
            raise UsbError("usb.error.missing")
        matches = [
            dev
            for dev in result.devices
            if dev.kind == expected.kind
            and (key in dev.keys if key else dev.open_target == expected.open_target)
        ]
        if len(matches) != 1 or not matches[0].open_target:
            raise UsbError("usb.error.missing", permanent=False)
        actual = match_usb_device(expected, matches[0], key)
        if actual and self._location:
            actual = self._location.observe(actual)
        if not actual or any(not expected.prop(k) for k in ("vid", "pid")):
            raise UsbError("usb.error.missing", permanent=False)
        if "devices.warning.no_access" in actual.warnings:
            raise UsbError("usb.error.access")
        if "usb.error.winusb" in actual.warnings:
            raise UsbError("usb.error.winusb")
        self.check()
        return actual

    @contextmanager
    def driver(self, *, generic: bool = False) -> Generator[None, None, None]:
        self.check()
        try:
            yield
        except (UsbError, RequestError, UncertainWrite, WriteNotStarted):
            raise
        except ImportError as exc:
            raise UsbError("usb.error.library") from exc
        except Exception as exc:
            raise self._failure(exc, generic) from exc

    def _failure(self, exc: Exception, generic: bool) -> UsbError:
        code = getattr(exc, "backend_error_code", None)
        system = getattr(exc, "errno", None)
        if timed_out(exc):
            return UsbError("usb.error.timeout", permanent=False)
        if code == -4 or system in (errno.ENODEV, errno.ENOENT):
            return UsbError("usb.error.missing", permanent=False)
        if code == -6 or system == errno.EBUSY:
            return UsbError("usb.error.busy")
        if generic and self.platform == "win32":
            return UsbError("usb.error.winusb")
        if code == -3 or system in (errno.EACCES, errno.EPERM):
            return UsbError("usb.error.access")
        return UsbError("usb.error.io", permanent=False)

    def check(self) -> None:
        if self.cancelled.is_set():
            raise UsbError("usb.error.cancelled")

    def take_reply(self) -> Chunk | None:
        reply, self.reply = self.reply, None
        return reply

    def pending(self, timeout_s: float) -> Chunk | None:
        if self.reply is not None:
            return self.take_reply()
        if timeout_s > 0 and not self.cancelled.wait(timeout_s):
            self._poll_presence()
        return None

    def _poll_presence(self) -> None:
        # Control IN and feature GET must never be issued as presence probes.
        # One scan at a time, independent of the GUI, without blocking close.
        opened = self._opened
        if opened is None:
            return
        pending = self._presence
        if pending is None:
            if time.monotonic() < self._next_scan:
                return
            future: Future[ScanResult] = Future()
            self._presence = future

            def scan() -> None:
                try:
                    future.set_result(self._scan())
                except Exception as exc:
                    future.set_exception(exc)

            Thread(target=scan, daemon=True, name="protobench-usb-presence").start()
        elif pending.done():
            self._presence = None
            self._next_scan = time.monotonic() + 0.5
            if pending.exception() is None and not pending.result().errors:
                current = self._match(opened, pending.result())
                if current.open_target != opened.open_target or current.prop(
                    "address"
                ) != opened.prop("address"):
                    raise UsbError("usb.error.missing", permanent=False)
                self._opened = current

    def control(self, op: ControlOp) -> None:
        raise RequestError("usb.error.control")

    def cancel(self) -> None:
        self.cancelled.set()
