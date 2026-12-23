"""A returned cancellation must not start I/O or free a still-owned physical target."""

from __future__ import annotations

from dataclasses import replace
from threading import Event
from time import monotonic, sleep
from unittest.mock import MagicMock

import pytest

from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.ports import WorkerBinding
from protobench.application.transport.session import ChannelSession
from protobench.domain.devices import DeviceInfo, DeviceKey, ScanResult, usb_keys
from protobench.domain.transport import (
    ChannelError,
    ChannelState,
    Rx,
    SendRequest,
    SessionEvent,
    TransactionDone,
    TransactionSent,
    Tx,
    TxStatus,
)
from protobench.domain.usb import HidSettings
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.infrastructure.transports.usb import HidBackend, UsbBackend, UsbError
from protobench.infrastructure.transports.worker import ChannelWorker
from unit.test_channel_session import FakeClock
from unit.test_usb_transports import HID, SETTINGS, generic
from unit.test_usb_worker import feature


def _driver(mode: str) -> tuple[HidBackend | UsbBackend, MagicMock, bytes]:
    backend: HidBackend | UsbBackend
    if mode in ("output", "get", "set"):
        backend, device = feature("output" if mode == "output" else "feature")
        transfer = {
            "output": device.write,
            "get": device.get_feature_report,
            "set": device.send_feature_report,
        }[mode]
        transfer.return_value = b"\0YES" if mode == "get" else 5
    else:
        value = replace(
            SETTINGS,
            transfer="control" if mode in ("in", "out") else mode,
            request_type=128 if mode == "in" else 64,
            length=1,
        )
        backend, device, _ = generic(value)
        if mode == "interrupt":
            for endpoint in next(iter(next(iter(device)))):
                endpoint.bmAttributes = 3
        transfer = device.ctrl_transfer if value.transfer == "control" else device.write
        transfer.return_value = b"Y" if mode == "in" else 1
    return backend, transfer, b"" if mode in ("get", "in") else b"X"


@pytest.mark.parametrize("mode", ["output", "get", "set", "bulk", "interrupt", "in", "out"])
@pytest.mark.parametrize("stop", ["cancel", "expire"])
@pytest.mark.parametrize("response", [True, False])
def test_stop_before_dispatch_keeps_next_request_usable(
    mode: str, stop: str, response: bool
) -> None:
    backend, transfer, data = _driver(mode)
    events: list[SessionEvent] = []
    delivery = SessionDelivery(lambda _: None)
    clock = FakeClock()
    worker = ChannelWorker(lambda: backend, delivery, clock)

    def observe(event: SessionEvent) -> None:
        events.append(event)
        if isinstance(event, TransactionSent) and event.tx_id == 1:
            if stop == "cancel":
                worker.cancel(1)
            else:
                clock.now += 1_000_000_000
        if isinstance(event, TransactionDone) and event.tx_id == 2:
            worker.close()

    delivery.observer = observe
    worker.submit(SendRequest(1, data, expect_response=response, timeout_ms=1000))
    worker.submit(SendRequest(2, data))
    worker.start()
    try:
        assert worker.join(0.6)
    finally:
        worker.close()
        assert worker.join(2)
    assert transfer.call_count == 1
    status = TxStatus.CANCELLED if stop == "cancel" else TxStatus.TIMEOUT
    assert [(e.tx_id, e.status) for e in events if isinstance(e, TransactionDone)] == [
        (1, status),
        (2, TxStatus.SENT),
    ]
    assert [e.tx_id for e in events if isinstance(e, Tx)] == [2]
    assert all(e.matched_tx_id == 2 for e in events if isinstance(e, Rx))
    assert not any(isinstance(e, ChannelError) for e in events)


def test_cancel_before_retry_does_not_dispatch_again() -> None:
    backend, dev, _ = generic(SETTINGS)
    clock = FakeClock()
    dev.write.return_value = 1

    def timeout(*args: object, **kwargs: object) -> None:
        clock.now += 1_000_000_000
        raise TimeoutError

    dev.read.side_effect = timeout
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, clock)

    def observe(event: SessionEvent) -> None:
        if isinstance(event, TransactionSent) and event.attempt == 2:
            worker.cancel(event.tx_id)
        if isinstance(event, TransactionDone):
            worker.close()

    delivery.observer = observe
    worker.submit(SendRequest(1, b"X", expect_response=True, timeout_ms=1000, retries=1))
    worker.start()
    try:
        assert worker.join(2)
    finally:
        worker.close()
    dev.write.assert_called_once()
    assert [e.status for e in delivery.drain_control() if isinstance(e, TransactionDone)] == [
        TxStatus.CANCELLED
    ]


def _wait(session: ChannelSession, expected: ChannelState) -> None:
    end = monotonic() + 2
    while monotonic() < end:
        session.drain_control()
        if session.state == expected:
            return
        sleep(0.002)
    raise AssertionError(session.state)


def _reopen(b: ChannelSession, workers: list[ChannelWorker], second: MagicMock) -> None:
    # The native helper releases ownership immediately after close returns.
    end = monotonic() + 2
    b.set_experiment_running(False)
    while monotonic() < end:
        b.open()
        if not workers[-1].join(0.02):
            break
        _wait(b, ChannelState.CLOSED)
    _wait(b, ChannelState.OPEN)
    sent = Event()
    b.send_manual(b"NEW").on_done(lambda _: sent.set())
    while not sent.is_set() and monotonic() < end:
        b.drain_control()
        sleep(0.002)
    assert sent.is_set()
    second.send_feature_report.assert_called_once_with(b"\0NEW\0")


@pytest.mark.parametrize("action", ["cancel", "timeout", "close"])
@pytest.mark.parametrize("stable", [True, False])
def test_owned_until_native_close_returns(action: str, stable: bool) -> None:
    info = HID if stable else replace(HID, keys=())
    entered, release, closing, finish = Event(), Event(), Event(), Event()
    native, first, second = MagicMock(), MagicMock(), MagicMock()
    native.device.side_effect = [first, second]
    for dev in (first, second):
        dev.get_serial_number_string.return_value = "f"

    def block(data: bytes) -> int:
        entered.set()
        assert release.wait(7)
        return len(data)

    def close() -> None:
        closing.set()
        assert finish.wait(7)

    first.send_feature_report.side_effect = block
    first.close.side_effect = close
    second.send_feature_report.return_value = 5
    workers: list[ChannelWorker] = []
    clock = PerfCounterClock()

    def make(info: DeviceInfo, key: DeviceKey | None) -> HidBackend:
        return HidBackend(
            HidSettings("feature", 0, 4),
            info,
            lambda: ScanResult(info.kind, (info,)),
            "win32",
            lambda: native,
            key=key,
        )

    def session(name: str, key: DeviceKey | None) -> ChannelSession:
        def factory(delivery: SessionDelivery) -> WorkerBinding:
            worker = ChannelWorker(lambda: make(info, key), delivery, clock)
            workers.append(worker)
            return WorkerBinding(worker)

        return ChannelSession(name, factory, clock)

    a = session("a", info.keys[0] if stable else None)
    b = session("b", info.keys[1] if stable else None)

    def denied(s: ChannelSession) -> None:
        s.open()
        assert workers[-1].join(0.5)
        _wait(s, ChannelState.CLOSED)
        assert native.device.call_count == 1

    try:
        a.open()
        _wait(a, ChannelState.OPEN)
        tx = None
        if action == "timeout":
            workers[0].submit(SendRequest(1, b"OLD", timeout_ms=150))
        else:
            tx = a.send_manual(b"OLD")
        assert entered.wait(1)
        if action == "close":
            a.close()
        elif action == "cancel":
            assert tx is not None
            tx.cancel()
        assert workers[0].join(0.75)
        _wait(a, ChannelState.CLOSED)
        denied(a)
        b.set_experiment_running(True)
        denied(b)
        release.set()
        assert closing.wait(1)
        denied(a)
        denied(b)
        assert not second.send_feature_report.called
        finish.set()
        _reopen(b, workers, second)
    finally:
        release.set()
        finish.set()
        for worker in workers:
            worker.close()
            assert worker.join(2)
        assert closing.wait(1)
    first.close.assert_called_once_with()
    second.close.assert_called_once_with()


def test_distinct_locations_with_shared_serial_may_open_together() -> None:
    sibling = replace(HID, open_target="another", keys=usb_keys(1, 2, serial="f", location="3-5"))
    driver = MagicMock()
    driver.device.return_value.get_serial_number_string.return_value = "f"

    def backend(info: DeviceInfo) -> HidBackend:
        return HidBackend(
            HidSettings(),
            info,
            lambda: ScanResult(info.kind, (HID, sibling)),
            "win32",
            lambda: driver,
            key=info.keys[1],
        )

    a, b, c = backend(HID), backend(sibling), backend(HID)
    try:
        a.open()
        b.open()
        with pytest.raises(UsbError, match="busy"):
            c.open()
        assert driver.device.call_count == 2
    finally:
        a.close()
        b.close()
        c.close()


def test_cancel_during_control_in_records_late_response_only() -> None:
    from protobench.domain.transport import LateResponse

    backend, dev, _ = generic(replace(SETTINGS, transfer="control"))
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, PerfCounterClock())

    def receive(*args: object, **kwargs: object) -> bytes:
        worker.cancel(1)
        return b"LATE"

    dev.ctrl_transfer.side_effect = receive
    events: list[SessionEvent] = []

    def observe(event: SessionEvent) -> None:
        events.append(event)
        if isinstance(event, TransactionDone) and event.tx_id == 2:
            worker.close()

    delivery.observer = observe
    worker.submit(SendRequest(1, b"", expect_response=True, timeout_ms=50))
    worker.submit(SendRequest(2, b""))
    worker.start()
    try:
        assert worker.join(2)
    finally:
        worker.close()
    assert [e.status for e in events if isinstance(e, TransactionDone)] == [
        TxStatus.CANCELLED,
        TxStatus.SENT,
    ]
    assert [e.tx_id for e in events if isinstance(e, LateResponse)] == [1]
    assert [e.matched_tx_id for e in events if isinstance(e, Rx)] == [1, 2]


def test_cancel_empty_bulk_does_not_publish_phantom_tx() -> None:
    backend, dev, _ = generic(SETTINGS)
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, PerfCounterClock())

    def observe(event: SessionEvent) -> None:
        if isinstance(event, TransactionSent):
            worker.cancel(event.tx_id)
        if isinstance(event, TransactionDone):
            worker.close()

    delivery.observer = observe
    worker.submit(SendRequest(1, b""))
    worker.start()
    try:
        assert worker.join(2)
    finally:
        worker.close()
    dev.write.assert_not_called()
    assert not delivery.drain_bulk(0)
    assert [e.status for e in delivery.drain_control() if isinstance(e, TransactionDone)] == [
        TxStatus.CANCELLED
    ]


@pytest.mark.parametrize("hid_first", [True, False])
def test_windows_cached_serial_blocks_other_transport_until_close(hid_first: bool) -> None:
    from threading import Thread, current_thread
    from protobench.infrastructure.discovery.hid_hidapi import HidapiDiscovery
    from unit.test_usb_transports import INFO

    info = HidapiDiscovery.describe(
        dict(
            path=b"hid#fixture",
            vendor_id=1,
            product_id=2,
            serial_number="Ab7",
            bus_type=1,
            interface_number=0,
        )
    )
    module = MagicMock()
    hid_device = module.device.return_value
    hid_device.get_serial_number_string.return_value = "Ab7"
    hid = HidBackend(
        HidSettings("feature", 0, 4),
        info,
        lambda: ScanResult(info.kind, (info,)),
        "win32",
        lambda: module,
        key=info.keys[0],
    )
    cfg = replace(SETTINGS, detach=False)
    _, dev, driver = generic(cfg, "win32")
    dev.serial_number = "Ab7"
    cached = replace(
        INFO,
        keys=usb_keys(1, 2, serial="AB7", location="3-4"),
        properties=tuple(
            replace(p, value="AB7", source="SetupAPI") if p.key == "serial_number" else p
            for p in INFO.properties
        ),
    )
    usb = UsbBackend(
        cfg,
        cached,
        lambda: ScanResult(cached.kind, (cached,)),
        "win32",
        lambda: driver,
        lambda: 17,
        key=cached.keys[0],
    )
    entered, release, closing, finish = Event(), Event(), Event(), Event()
    owners: list[Thread] = []

    def block(*args: object, **kwargs: object) -> int:
        owners.append(current_thread())
        entered.set()
        assert release.wait(5)
        return 5 if hid_first else 3

    def close(*args: object) -> None:
        closing.set()
        assert finish.wait(5)

    first, second = (hid, usb) if hid_first else (usb, hid)
    start, send = (
        (driver.util.claim_interface, dev.write)
        if hid_first
        else (hid_device.open_path, hid_device.send_feature_report)
    )
    send.return_value = 3 if hid_first else 5
    if hid_first:
        hid_device.send_feature_report.side_effect = block
        hid_device.close.side_effect = close
    else:
        dev.write.side_effect = block
        driver.util.dispose_resources.side_effect = close

    worker = ChannelWorker(lambda: first, SessionDelivery(lambda _: None), PerfCounterClock())
    worker.submit(SendRequest(1, b"OLD"))
    worker.start()
    try:
        assert entered.wait(2)
        worker.close()
        if hid_first:
            assert worker.join(1)
        with pytest.raises(UsbError, match="busy"):
            second.open()
        release.set()
        assert closing.wait(2)
        with pytest.raises(UsbError, match="busy"):
            second.open()
        start.assert_not_called()
        send.assert_not_called()
        finish.set()
        owners[0].join(2)
        assert not owners[0].is_alive()
        second.open()
        assert second.write(b"NEW", 1) == 3
        start.assert_called_once()
        send.assert_called_once()
    finally:
        worker.close()
        release.set()
        finish.set()
        second.close()
        assert worker.join(2)
        for owner in owners:
            owner.join(2)


@pytest.mark.parametrize("action", ["forget", "reselect"])
def test_idle_usb_identity_protects_write_and_final_close(action: str) -> None:
    from protobench.application.connection_profiles import ChannelDraft
    from protobench.application.transport.channel_state import ChannelKindBook
    from protobench.infrastructure.discovery.hid_hidapi import HidapiDiscovery
    from unit.test_usb_transports import cached_usb_scan

    many, one = cached_usb_scan(4, 5), cached_usb_scan(4)
    chosen = many.devices[0]
    key = chosen.keys[0]
    settings = replace(SETTINGS, detach=False, transfer="control", request_type=64, length=3)
    draft = ChannelDraft(settings, device=key)
    book = ChannelKindBook()
    book.set("old", chosen.kind)
    book.set_device("old", draft, chosen)
    _, dev, driver = generic(settings, "win32")
    dev.serial_number = "AbC"
    entered, finish, closing, release = Event(), Event(), Event(), Event()
    sparse_again = Event()
    scans = iter((many, one))

    def scan() -> ScanResult:
        if result := next(scans, None):
            return result
        sparse_again.set()
        return many

    def send(*args: object, **kwargs: object) -> int:
        entered.set()
        assert finish.wait(5)
        return 3

    def dispose(*args: object) -> None:
        closing.set()
        assert release.wait(5)

    dev.ctrl_transfer.side_effect = send
    driver.util.dispose_resources.side_effect = dispose
    first = UsbBackend(
        settings,
        chosen,
        scan,
        "win32",
        lambda: driver,
        lambda: 17,
        key=key,
        location=book.usb_location("old"),
    )
    worker = ChannelWorker(lambda: first, SessionDelivery(lambda _: None), PerfCounterClock())
    hid = HidapiDiscovery.describe(
        dict(path=b"hid#fixture", vendor_id=1, product_id=2, serial_number="AbC", bus_type=1)
    )
    module = MagicMock()
    device = module.device.return_value
    device.get_serial_number_string.return_value = "AbC"
    device.send_feature_report.return_value = 5
    second = HidBackend(
        HidSettings("feature", 0, 4),
        hid,
        lambda: ScanResult(hid.kind, (hid,)),
        "win32",
        lambda: module,
        key=hid.keys[0],
    )

    worker.start()
    try:
        assert sparse_again.wait(3)
        worker.submit(SendRequest(1, b"OLD"))
        assert entered.wait(2)
        worker.close()
        if action == "forget":
            book.forget("old")
        else:
            book.set_device("old", draft, chosen)
            replacement = book.usb_location("old")
            assert replacement and replacement.observe(
                cached_usb_scan(4, serial="OTHER").devices[0]
            )
        with pytest.raises(UsbError, match="busy"):
            second.open()
        finish.set()
        assert closing.wait(2)
        with pytest.raises(UsbError, match="busy"):
            second.open()
        device.open_path.assert_not_called()
        release.set()
        assert worker.join(2)
        second.open()
        assert second.write(b"NEW", 1) == 3
        device.open_path.assert_called_once()
    finally:
        worker.close()
        finish.set()
        release.set()
        second.close()
        assert worker.join(2)


@pytest.mark.parametrize(
    "stage",
    ["find", "configuration", "driver", "detach", "configure", "claim", "alternate", "write"],
)
@pytest.mark.parametrize("native", ["OTHER", "", "ABC"])
def test_usb_reconciles_new_serial_before_next_action(stage: str, native: str) -> None:
    from protobench.application.transport.channel_state import UsbLocation
    from unit.test_usb_transports import cached_usb_scan

    many, one = cached_usb_scan(4, 5), cached_usb_scan(4)
    info = many.devices[0]
    location = UsbLocation(info, info.keys[0])
    settings = replace(SETTINGS, detach=stage in ("driver", "detach"))
    _, device, module = generic(settings)
    device.serial_number = native
    device.write.return_value = 3
    if stage == "configure":
        device.get_active_configuration.return_value.bConfigurationValue = 1
    backend = UsbBackend(
        settings,
        info,
        lambda: many,
        "linux",
        lambda: module,
        lambda: 17,
        key=info.keys[0],
        location=location,
    )

    def learn() -> None:
        assert location.observe(one.devices[0])
        assert location.observe(info)
        assert location.info.prop("serial_number") == "ABC"

    calls = {
        "find": module.core.find,
        "configuration": device.get_active_configuration,
        "driver": device.is_kernel_driver_active,
        "detach": device.detach_kernel_driver,
        "configure": device.set_configuration,
        "claim": module.util.claim_interface,
        "alternate": device.set_interface_altsetting,
    }
    if stage != "write":
        pending = calls[stage]

        def complete(*args: object, **kwargs: object) -> object:
            learn()
            return pending.return_value

        pending.side_effect = complete
    try:
        if native == "ABC":
            backend.open()
            if stage == "write":
                learn()
            assert backend.write(b"NEW", 1) == 3
            device.write.assert_called_once()
        elif stage == "write":
            backend.open()
            learn()
            with pytest.raises(UsbError, match="missing"):
                backend.write(b"NEW", 1)
            device.write.assert_not_called()
        else:
            with pytest.raises(UsbError, match="missing"):
                backend.open()
            if stage not in ("claim", "alternate"):
                module.util.claim_interface.assert_not_called()
            if stage != "alternate":
                device.set_interface_altsetting.assert_not_called()
            if stage != "detach":
                device.detach_kernel_driver.assert_not_called()
            if stage == "find":
                device.get_active_configuration.assert_not_called()
    finally:
        backend.close()
    module.util.dispose_resources.assert_called_once_with(device)
    assert module.util.release_interface.call_count == module.util.claim_interface.call_count
    assert device.attach_kernel_driver.call_count == device.detach_kernel_driver.call_count


def test_usb_verified_serial_is_scoped_to_one_open() -> None:
    from unittest.mock import PropertyMock
    from protobench.application.transport.channel_state import UsbLocation
    from unit.test_usb_transports import cached_usb_scan

    many, one = cached_usb_scan(4, 5), cached_usb_scan(4)
    info = many.devices[0]
    location = UsbLocation(info, info.keys[0])
    settings = replace(SETTINGS, detach=False)
    _, device, module = generic(settings, "win32")
    serial = PropertyMock(side_effect=["AbC", "OTHER"])
    type(device).serial_number = serial
    device.write.return_value = 1
    backend = UsbBackend(
        settings,
        info,
        lambda: many,
        "win32",
        lambda: module,
        lambda: 17,
        key=info.keys[0],
        location=location,
    )
    try:
        backend.open()
        serial.assert_not_called()
        assert location.observe(one.devices[0])
        assert backend.write(b"A", 1) == backend.write(b"B", 1) == 1
        serial.assert_called_once()
        backend.close()
        with pytest.raises(UsbError, match="missing"):
            backend.open()
    finally:
        backend.close()
    assert serial.call_count == module.util.dispose_resources.call_count == 2
    module.util.claim_interface.assert_called_once()


@pytest.mark.parametrize("outcome", ["cancel", "timeout", "mismatch"])
def test_late_usb_serial_preflight_preserves_control_budget(
    outcome: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from unittest.mock import PropertyMock
    from protobench.application.transport.channel_state import UsbLocation
    from protobench.application.transport.ports import WriteNotStarted
    from protobench.infrastructure.transports.usb import generic as adapter
    from unit.test_usb_transports import cached_usb_scan

    many, one = cached_usb_scan(4, 5), cached_usb_scan(4)
    info = many.devices[0]
    location = UsbLocation(info, info.keys[0])
    settings = replace(SETTINGS, detach=False, transfer="control", request_type=128)
    _, device, module = generic(settings, "win32")
    backend = UsbBackend(
        settings,
        info,
        lambda: many,
        "win32",
        lambda: module,
        lambda: 17,
        key=info.keys[0],
        location=location,
    )
    cancelled = Event()
    now = 0.0

    def serial() -> str:
        nonlocal now
        if outcome == "cancel":
            cancelled.set()
        if outcome == "timeout":
            now = 2.0
        return "OTHER" if outcome == "mismatch" else "AbC"

    monkeypatch.setattr(adapter, "time", SimpleNamespace(monotonic=lambda: now))
    type(device).serial_number = PropertyMock(side_effect=serial)
    backend.open()
    try:
        assert location.observe(one.devices[0])
        if outcome == "mismatch":
            with pytest.raises(UsbError, match="missing"):
                backend.write(b"", 1)
        else:
            with pytest.raises(WriteNotStarted) as error:
                backend.write_interruptible(b"", 1, cancelled.is_set)
            assert error.value.cancelled == (outcome == "cancel")
        device.ctrl_transfer.assert_not_called()
    finally:
        backend.close()
