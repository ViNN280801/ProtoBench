"""Physical target exclusion and bounded waits for native calls without timeouts."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from concurrent.futures import Future
from threading import Event, Lock, Thread

from protobench.application.transport.channel_state import UsbLocation
from protobench.application.transport.ports import UncertainWrite, WriteNotStarted
from protobench.domain.devices import ChannelKind, DeviceInfo, ScanResult, normalise_mac


class TargetLease:
    """An opened or opening native target, retained even if its worker exits."""

    def __init__(self, info: DeviceInfo, location: UsbLocation | None = None) -> None:
        self._info = info
        # Keep this selection alive independently of the tab through final close.
        self._location = location

    @property
    def info(self) -> DeviceInfo:
        return self._location.info if self._location else self._info

    def release(self) -> None:
        """Call only after native close succeeds or an open definitely failed."""
        with _lock:
            _owners.discard(self)


_lock = Lock()
_owners: set[TargetLease] = set()


def _same_endpoint(held: DeviceInfo, candidate: DeviceInfo) -> bool:
    if held.open_target != candidate.open_target:
        return False
    if held.kind != ChannelKind.USB or held.prop("port_path"):
        return True
    # Without port topology PyUSB shows a model label, shared by all units.
    # Use bus and address only as current coordinates, never as stable keys.
    return all(held.prop(k) == candidate.prop(k) for k in ("bus", "address"))


def same_usb_serial(expected: str, observed: str, platform: str) -> bool:
    """Windows SetupAPI and the device can spell the same serial differently."""
    return expected == observed or (
        platform == "win32" and expected.casefold() == observed.casefold()
    )


def _interface_index(info: DeviceInfo) -> str:
    index = info.prop("if_index")
    return index.lstrip("0") if index.isdecimal() else ""


def _adapter_conflict(held: DeviceInfo, candidate: DeviceInfo, scan: ScanResult) -> bool:
    # The live index and local MAC can survive a rename. Neither is a
    # persistent profile key. Never rely on a shared address alone to reopen.
    index = _interface_index(held)
    if index and index == _interface_index(candidate):
        return True
    mac = normalise_mac(held.prop("mac"))
    if not mac or mac != normalise_mac(candidate.prop("mac")):
        return False
    return not any(
        row.kind == held.kind
        and row.open_target
        and row.open_target != candidate.open_target
        and normalise_mac(row.prop("mac")) == mac
        and (_interface_index(row) == index if index else row.open_target == held.open_target)
        for row in scan.devices
    )


def _conflict(held: DeviceInfo, candidate: DeviceInfo, scan: ScanResult, platform: str) -> bool:
    # Compare the resolved hardware, independently of the alias used to open it.
    if candidate.kind != held.kind:
        if {candidate.kind, held.kind} != {ChannelKind.USB, ChannelKind.HID}:
            return False
        hid, usb = (candidate, held) if candidate.kind == ChannelKind.HID else (held, candidate)
        if port := hid.prop("usb_port"):
            if usb.prop("port_path"):
                return port == usb.prop("port_path")
        return (
            bool(hid.prop("serial_number"))
            and all(hid.prop(k) == usb.prop(k) for k in ("vid", "pid"))
            and same_usb_serial(usb.prop("serial_number"), hid.prop("serial_number"), platform)
        )
    if _same_endpoint(held, candidate):
        return True
    if held.kind == ChannelKind.ETHERNET and _adapter_conflict(held, candidate, scan):
        return True
    common = set(held.keys).intersection(candidate.keys)
    if not common:
        return False
    if any(key.tier not in ("serial", "mac") for key in common):
        return True
    # A serial or MAC may be shared. Require fresh evidence of two distinct
    # locations, so a rename or replug alone cannot bypass a reservation.
    return not any(
        row.kind == held.kind and _same_endpoint(held, row) and common.issubset(row.keys)
        for row in scan.devices
    )


def claim_target(
    info: DeviceInfo,
    scan: ScanResult,
    *,
    platform: str = sys.platform,
    location: UsbLocation | None = None,
) -> TargetLease | None:
    """Reserve a freshly resolved target before open. Never hold a lock over I/O."""
    with _lock:
        owner = TargetLease(info, location)
        candidate = owner.info
        if any(_conflict(held.info, candidate, scan, platform) for held in _owners):
            return None
        _owners.add(owner)
        return owner


def _finalize(cleanup: Callable[[], None] | None) -> None:
    if cleanup is None:
        return
    try:
        cleanup()
    except Exception:
        # The worker already reported uncertain completion.
        # A failed close keeps the reservation until process exit.
        pass


def run_native[T](
    operation: Callable[[], T],
    deadline: float,
    cancelled: Callable[[], bool],
    abandon: Callable[[], Callable[[], None]],
    uncertain_key: str,
) -> T:
    """Lend a handle to a daemon. Only that daemon may run abandoned cleanup.

    The caller detaches the handle and its reservation together in abandon().
    Even when the native result is already available, close must not run inline.
    """
    result: Future[T] = Future()
    done, decided = Event(), Event()
    cancellation = Event()

    def stopped() -> bool:
        if cancelled():
            cancellation.set()
        return cancellation.is_set()

    cleanup: Callable[[], None] | None = None

    def invoke() -> None:
        if stopped() or time.monotonic() >= deadline:
            result.cancel()
            done.set()
            return
        if not result.set_running_or_notify_cancel():
            return
        try:
            result.set_result(operation())
        except Exception as exc:
            result.set_exception(exc)
        finally:
            done.set()
            decided.wait()
            _finalize(cleanup)

    if stopped() or time.monotonic() >= deadline:
        raise WriteNotStarted(cancelled=cancellation.is_set())
    Thread(target=invoke, daemon=True, name="protobench-native-transfer").start()
    try:
        while not stopped() and (left := deadline - time.monotonic()) > 0:
            if done.wait(min(left, 0.005)):
                if not result.cancelled() and not stopped() and time.monotonic() < deadline:
                    return result.result()
                break
        if result.cancel():
            raise WriteNotStarted(cancelled=cancellation.is_set())
        cleanup = abandon()
        raise UncertainWrite(uncertain_key, cancelled=cancellation.is_set())
    finally:
        decided.set()
