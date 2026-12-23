"""The worker can leave promptly without racing native close or a later open."""

from __future__ import annotations

from concurrent.futures import Future
from dataclasses import replace
from threading import Event, Thread, current_thread
from time import monotonic
from unittest.mock import MagicMock

import pytest

from protobench.application.transport.ports import UncertainWrite, WriteNotStarted
from protobench.domain.devices import (
    ChannelKind,
    DeviceInfo,
    Prop,
    ScanResult,
    network_keys,
    usb_keys,
)
from protobench.infrastructure.transports import native
from unit.test_usb_transports import HID, INFO, SETTINGS, generic
from unit.test_usb_worker import feature


def test_completed_native_operation_cannot_close_inline(monkeypatch: pytest.MonkeyPatch) -> None:
    completed, closing, release, closed = Event(), Event(), Event(), Event()
    threads: list[Thread] = []
    errors: list[UncertainWrite] = []

    class Recorded(Future[int]):
        def set_result(self, result: int) -> None:
            super().set_result(result)
            completed.set()

    monkeypatch.setattr(native, "Future", Recorded)

    def operation() -> int:
        threads.append(current_thread())
        return 1

    def cleanup() -> None:
        threads.append(current_thread())
        closing.set()
        release.wait(3)
        closed.set()

    checking = False

    def cancelled() -> bool:
        nonlocal checking
        if current_thread() != worker:
            return False
        if not checking:
            checking = True
            return False
        return completed.wait(2)

    def send() -> None:
        try:
            native.run_native(operation, monotonic() + 3, cancelled, lambda: cleanup, "uncertain")
        except UncertainWrite as exc:
            errors.append(exc)

    worker = Thread(target=send)
    worker.start()
    try:
        assert closing.wait(2)
        worker.join(0.5)
        assert not worker.is_alive()
        assert len(errors) == 1 and errors[0].cancelled
        assert len(threads) == 2 and threads[0] is threads[1] and worker not in threads
        assert not closed.is_set()
    finally:
        release.set()
        worker.join(2)
    assert closed.wait(1)


@pytest.mark.parametrize("where", ["caller", "helper", "expired", "late"])
def test_unstarted_operation_has_no_traffic_or_abandonment(where: str) -> None:
    caller = current_thread()
    entered, release = Event(), Event()
    operation, abandon = MagicMock(), MagicMock()

    def cancelled() -> bool:
        if current_thread() == caller:
            if where == "late" and entered.is_set():
                return True
            return where == "caller"
        entered.set()
        if where == "late":
            release.wait(2)
        return where == "helper"

    try:
        with pytest.raises(WriteNotStarted) as error:
            deadline = monotonic() + (-1 if where == "expired" else 1)
            native.run_native(operation, deadline, cancelled, abandon, "uncertain")
    finally:
        release.set()
    assert error.value.cancelled == (where != "expired")
    operation.assert_not_called()
    abandon.assert_not_called()


def test_alias_does_not_bypass_occupied_target_after_rename() -> None:
    original = DeviceInfo(
        ChannelKind.ETHERNET, network_keys("00:01:02:03:04:05", "os1"), "one", "eth0"
    )
    renamed = replace(original, keys=network_keys("00:01:02:03:04:05", "os2"), open_target="eth1")
    lease = native.claim_target(original, ScanResult(original.kind, (original,)))
    assert lease is not None
    try:
        assert native.claim_target(renamed, ScanResult(renamed.kind, (renamed,))) is None
        other = native.claim_target(renamed, ScanResult(original.kind, (original, renamed)))
        assert other is not None
        other.release()
        other.release()
        assert native.claim_target(original, ScanResult(original.kind, (original,))) is None
    finally:
        lease.release()


def test_block_cross_kind_usb_and_hid_by_serial_or_port() -> None:
    lease = native.claim_target(INFO, ScanResult(INFO.kind, (INFO,)))
    assert lease is not None
    try:
        for hid in (HID, replace(HID, properties=(Prop("usb", "usb_port", "3-4", "fixture"),))):
            assert native.claim_target(hid, ScanResult(hid.kind, (hid,))) is None
        peer = replace(HID, keys=usb_keys(1, 2, serial="new"), properties=())
        other = native.claim_target(peer, ScanResult(peer.kind, (peer,)))
        assert other is not None
        other.release()
    finally:
        lease.release()


def test_failed_hid_open_releases_target_after_cleanup() -> None:
    backend, dev = feature()
    dev.open_path.side_effect = OSError()
    with pytest.raises(OSError):
        backend.open()
    dev.close.assert_called_once()
    backend.close()
    next_backend, _ = feature()
    next_backend.open()
    next_backend.close()


def test_repeated_close_cannot_release_target_after_failed_native_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Isolate the deliberately permanent reservation from the other scenarios.
    monkeypatch.setattr(native, "_owners", set())
    backend, dev = feature()
    backend.open()
    dev.close.side_effect = OSError()
    with pytest.raises(OSError):
        backend.close()
    backend.close()
    with pytest.raises(OSError, match="busy"):
        feature()[0].open()


@pytest.mark.parametrize("stop", [True, False])
def test_generic_preflight_rechecks_cancel_and_remaining_budget(stop: bool) -> None:
    backend, dev, _ = generic(SETTINGS)
    backend.open()
    try:
        with pytest.raises(WriteNotStarted) as error:
            backend.write_interruptible(b"x", 1 if stop else 0, lambda: stop)
        assert error.value.cancelled == stop
        dev.write.assert_not_called()
    finally:
        backend.close()


def test_usb_model_label_is_not_an_exclusive_os_path() -> None:
    def row(serial: str, address: str) -> DeviceInfo:
        return replace(
            INFO,
            open_target="usb:0001:0002",
            keys=usb_keys(1, 2, serial=serial),
            properties=(
                Prop("usb", "bus", "3", "fixture"),
                Prop("usb", "address", address, "fixture"),
            ),
        )

    a, b = row("first", "1"), row("second", "2")
    scan = ScanResult(a.kind, (a, b))
    lease = native.claim_target(a, scan)
    assert lease is not None
    try:
        other = native.claim_target(b, scan)
        assert other is not None
        other.release()
        assert native.claim_target(a, scan) is None
    finally:
        lease.release()


@pytest.mark.parametrize(
    "platform,serial,port",
    [("linux", "F", ""), ("darwin", "F", ""), ("win32", "other", ""), ("win32", "F", "3-5")],
)
def test_usb_hid_separate_targets_remain_available(platform: str, serial: str, port: str) -> None:
    hid = replace(
        HID,
        keys=usb_keys(1, 2, serial=serial),
        properties=tuple(
            replace(p, value=serial) if p.key == "serial_number" else p for p in HID.properties
        )
        + (Prop("usb", "usb_port", port, "fixture"),),
    )
    lease = native.claim_target(INFO, ScanResult(INFO.kind, (INFO,)), platform=platform)
    assert lease is not None
    try:
        other = native.claim_target(hid, ScanResult(hid.kind, (hid,)), platform=platform)
        assert other is not None
        other.release()
    finally:
        lease.release()


def test_learned_usb_alias_survives_sparse_scan_without_following_another_port() -> None:
    from protobench.infrastructure.transports.usb import UsbBackend
    from unit.test_usb_transports import cached_usb_scan

    many = cached_usb_scan(4, 5)
    selected = many.devices[0]
    scan = MagicMock(return_value=many)
    backend = UsbBackend(
        replace(SETTINGS, detach=False),
        selected,
        scan,
        "win32",
        MagicMock(),
        MagicMock(),
        key=selected.keys[0],
    )
    backend.resolve(claim=True)
    try:
        scan.return_value = cached_usb_scan(4)
        assert backend.resolve().prop("serial_number") == "ABC"
        scan.return_value = many
        assert backend.resolve().prop("serial_number") == "ABC"
        moved = cached_usb_scan(5)
        rival = native.claim_target(moved.devices[0], moved, platform="win32")
        if rival:
            rival.release()
        assert rival is None
        different = cached_usb_scan(5, serial="OTHER")
        peer = native.claim_target(different.devices[0], different, platform="win32")
        assert peer
        peer.release()
    finally:
        backend.close()
