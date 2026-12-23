"""Real worker and delivery with deterministic USB devices only."""

from __future__ import annotations

from dataclasses import replace
from threading import Event
from unittest.mock import MagicMock

import pytest

from protobench.application.exchange import Exchange
from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.ports import WorkerBinding
from protobench.application.transport.session import ChannelSession
from protobench.domain.devices import ScanResult
from protobench.domain.transport import (
    ChannelError,
    ChannelState,
    Rx,
    SendRequest,
    SessionEvent,
    StateChanged,
    TransactionDone,
    Tx,
    TxStatus,
)
from protobench.domain.usb import HidSettings
from protobench.infrastructure.capture import serialize
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.infrastructure.transports.usb import HidBackend, UsbBackend, UsbError
from protobench.infrastructure.transports.worker import ChannelWorker, ReconnectPolicy
from unit.test_usb_transports import generic, HID, INFO, SETTINGS


def feature(report: str = "feature") -> tuple[HidBackend, MagicMock]:
    driver = MagicMock()
    dev = driver.device.return_value
    dev.get_serial_number_string.return_value = "f"
    dev.read.return_value = []
    return HidBackend(
        HidSettings(report=report, report_length=4),
        HID,
        lambda: ScanResult(HID.kind, (HID,)),
        "win32",
        lambda: driver,
        key=HID.keys[0],
    ), dev


def run(backend: HidBackend | UsbBackend, *requests: SendRequest) -> list[SessionEvent]:
    delivered: list[SessionEvent] = []
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, PerfCounterClock())

    def observe(event: SessionEvent) -> None:
        delivered.append(event)
        if isinstance(event, TransactionDone) and event.tx_id == requests[-1].tx_id:
            worker.close()

    delivery.observer = observe
    for request in requests:
        worker.submit(request)
    worker.start()
    try:
        assert worker.join(2)
    finally:
        worker.close()
    return delivered


@pytest.mark.parametrize("control", [True, False])
def test_each_get_published_before_next_request(control: bool) -> None:
    backend: UsbBackend | HidBackend
    if control:
        backend, dev, _ = generic(replace(SETTINGS, transfer="control"))
        dev.ctrl_transfer.side_effect = [b"ONE", b"TWO"]
    else:
        backend, dev = feature()
        dev.get_feature_report.side_effect = [b"\0ONE", b"\0TWO"]
    events = run(backend, SendRequest(1, b""), SendRequest(2, b""))
    assert [(e.data, e.matched_tx_id) for e in events if isinstance(e, Rx)] == [
        (b"ONE", 1),
        (b"TWO", 2),
    ]


def test_manual_get_cannot_answer_later_set_or_retry() -> None:
    backend, dev = feature()
    dev.get_feature_report.return_value = b"\0OLD"
    dev.send_feature_report.return_value = 5
    events = run(
        backend,
        SendRequest(1, b""),
        SendRequest(2, b"NEW", expect_response=True, timeout_ms=60, retries=1),
    )
    assert [(e.status, e.response) for e in events if isinstance(e, TransactionDone)] == [
        (TxStatus.SENT, None),
        (TxStatus.TIMEOUT, None),
    ]
    assert dev.send_feature_report.call_count == 2
    assert [e.data for e in events if isinstance(e, Rx)] == [b"OLD"]


def test_awaited_get_keeps_its_reply() -> None:
    backend, dev = feature()
    dev.get_feature_report.side_effect = [b"\0OLD", b"\0NEW"]
    events = run(
        backend, SendRequest(1, b""), SendRequest(2, b"", expect_response=True, timeout_ms=200)
    )
    assert [e.response for e in events if isinstance(e, TransactionDone)] == [None, b"NEW"]
    assert [e.data for e in events if isinstance(e, Rx)] == [b"OLD", b"NEW"]


@pytest.mark.parametrize("mode", ["bulk", "feature", "output"])
def test_capture_records_accepted_bytes(mode: str) -> None:
    backend: UsbBackend | HidBackend
    if mode == "bulk":
        backend, dev, _ = generic(SETTINGS)
        dev.write.return_value = 2
        expected = b"AB"
        payload = b"ABCD"
        status = TxStatus.ERROR
    else:
        backend, dev = feature(mode)
        dev.send_feature_report.return_value = dev.write.return_value = 5
        expected = b"AB\0\0"
        payload = b"AB"
        status = TxStatus.SENT
    events = run(backend, SendRequest(1, payload))
    log = Exchange("test")
    for event in events:
        log.post(event)
    assert [e.status for e in events if isinstance(e, TransactionDone)] == [status]
    assert [e.data for e in events if isinstance(e, Tx)] == [expected]
    assert log.stats.tx_frames == 1 and log.stats.tx_bytes == len(expected)
    assert (
        b"".join(serialize(r, "bin") for r in log.since(0).records if r.direction == "tx")
        == expected
    )
    assert dev.write.call_count + dev.send_feature_report.call_count == 1
    if mode == "bulk":
        assert ChannelError("usb.error.partial") in events


@pytest.mark.parametrize("phase", ["configuration", "active", "claim"])
def test_close_during_native_acquisition(phase: str) -> None:
    backend, dev, usb = generic(SETTINGS)
    entered, release = Event(), Event()

    def blocked(*args: object) -> object:
        entered.set()
        release.wait(4)
        return MagicMock(bConfigurationValue=2)

    call = {
        "configuration": dev.get_active_configuration,
        "active": dev.is_kernel_driver_active,
        "claim": usb.util.claim_interface,
    }[phase]
    call.side_effect = blocked
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, PerfCounterClock())
    worker.start()
    try:
        assert entered.wait(2)
        worker.close()
        assert backend.cancelled.is_set()
    finally:
        release.set()
        assert worker.join(2)
    if phase == "claim":
        usb.util.release_interface.assert_called_once_with(dev, 3)
        dev.attach_kernel_driver.assert_called_once_with(3)
    else:
        dev.detach_kernel_driver.assert_not_called()
        usb.util.claim_interface.assert_not_called()
    dev.set_interface_altsetting.assert_not_called()
    usb.util.dispose_resources.assert_called_once_with(dev)
    assert StateChanged(ChannelState.OPEN) not in delivery.drain_control()


@pytest.mark.parametrize("fail", [True, False])
def test_never_detach_across_configurations(fail: bool) -> None:
    backend, dev, usb = generic(SETTINGS)
    dev.get_active_configuration.return_value.bConfigurationValue = 1
    if fail:
        usb.util.claim_interface.side_effect = OSError()
    with pytest.raises(UsbError, match="configuration"):
        backend.open()
    backend.close()
    dev.detach_kernel_driver.assert_not_called()
    dev.set_configuration.assert_not_called()
    dev.attach_kernel_driver.assert_not_called()
    usb.util.dispose_resources.assert_called_once_with(dev)


@pytest.mark.parametrize("fail", [True, False])
def test_failed_reattach_is_reported(fail: bool) -> None:
    backend, dev, usb = generic(SETTINGS)
    dev.get_active_configuration.return_value.bConfigurationValue = 2
    dev.attach_kernel_driver.side_effect = PermissionError(13, "denied")
    if fail:
        usb.util.claim_interface.side_effect = OSError()
    dev.write.return_value = 1
    events = run(backend, SendRequest(1, b"x"))
    assert events.count(ChannelError("usb.error.restore")) == 1
    usb.util.dispose_resources.assert_called_once_with(dev)


@pytest.mark.parametrize("port,serial", [(None, "f"), ((), "OTHER"), ((4,), "OTHER")])
def test_location_requires_positive_native_identity(
    port: tuple[int, ...] | None, serial: str
) -> None:
    backend, dev, usb = generic(SETTINGS)
    backend.key = INFO.keys[1]
    dev.port_numbers = port
    dev.serial_number = serial
    with pytest.raises(UsbError, match="missing"):
        backend.open()
    dev.detach_kernel_driver.assert_not_called()
    usb.util.claim_interface.assert_not_called()


def test_winusb_open_diagnostic_never_masks_pipe_fault() -> None:
    backend, dev, _ = generic(replace(SETTINGS, detach=False), "win32")

    class Stall(OSError):
        backend_error_code = -9

    dev.write.side_effect = Stall()
    dev.read.side_effect = FileNotFoundError(2, "missing")
    backend.open()
    with pytest.raises(UsbError, match="io") as error:
        backend.write(b"data", 1)
    assert not error.value.permanent
    with pytest.raises(UsbError, match="missing"):
        backend.read(64, 1)
    backend.close()


@pytest.mark.parametrize("stable", [True, False])
def test_experiment_reconnect_requires_stable_identity(stable: bool) -> None:
    first = HID if stable else replace(HID, keys=())
    replacement = first if stable else replace(first, system_name="replacement")
    unplugged, reopened = Event(), Event()
    driver = MagicMock()
    initial, next_device = MagicMock(), MagicMock()
    initial.get_serial_number_string.return_value = (
        next_device.get_serial_number_string.return_value
    ) = "f"

    def unplug(*args: object) -> None:
        unplugged.set()
        raise FileNotFoundError(2, "missing")

    initial.read.side_effect = unplug
    next_device.open_path.side_effect = lambda _: reopened.set()
    next_device.read.return_value = []
    driver.device.side_effect = [initial, next_device]
    clock = PerfCounterClock()

    def backend() -> HidBackend:
        return HidBackend(
            HidSettings(),
            first,
            lambda: ScanResult(first.kind, (replacement if unplugged.is_set() else first,)),
            "win32",
            lambda: driver,
            key=first.keys[0] if stable else None,
        )

    workers: list[ChannelWorker] = []

    def factory(delivery: SessionDelivery) -> WorkerBinding:
        workers.append(
            ChannelWorker(backend, delivery, clock, reconnect=ReconnectPolicy(1_000_000, 1_000_000))
        )
        return WorkerBinding(workers[-1], auto_reconnect=False)

    session = ChannelSession("fixture", factory, clock)
    session.set_experiment_running(True)
    session.open()
    try:
        assert unplugged.wait(2)
        if stable:
            assert reopened.wait(2)
        else:
            assert workers[0].join(0.5)
            next_device.open_path.assert_not_called()
    finally:
        session.close()
        assert workers[0].join(2)


@pytest.mark.parametrize("action", ["timeout", "cancel", "close"])
@pytest.mark.parametrize("report", ["feature", "output"])
def test_uncertain_call_never_reuses_handle(action: str, report: str) -> None:
    backend, dev = feature(report)
    entered, release, closed = Event(), Event(), Event()

    def block(*args: object) -> int | bytes:
        entered.set()
        release.wait(4)
        return b"\0LATE" if report == "feature" else 5

    dev.write.side_effect = dev.get_feature_report.side_effect = block
    dev.close.side_effect = closed.set
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, PerfCounterClock())
    worker.set_reconnect_enabled(True)
    worker.submit(
        SendRequest(
            1, b"" if report == "feature" else b"a", timeout_ms=100 if action == "timeout" else 2000
        )
    )
    worker.submit(SendRequest(2, b"NEXT"))
    worker.start()
    try:
        assert entered.wait(1)
        if action == "close":
            worker.close()
        elif action == "cancel":
            worker.cancel(1)
        assert worker.join(0.75)
        assert not closed.is_set()
    finally:
        worker.close()
        release.set()
        assert worker.join(2)
    assert closed.wait(2)
    dev.close.assert_called_once_with()
    assert dev.write.call_count + dev.get_feature_report.call_count == 1
    assert not delivery.drain_bulk(0)
    states = [e.status for e in delivery.drain_control() if isinstance(e, TransactionDone)]
    assert states[0] == (TxStatus.TIMEOUT if action == "timeout" else TxStatus.CANCELLED)
    assert len(states) == 2 and states[1] in (TxStatus.ERROR, TxStatus.CANCELLED)


def test_location_with_duplicate_serial_claims_right_port() -> None:
    from protobench.domain.devices import usb_keys

    sibling = replace(INFO, keys=usb_keys(1, 2, serial="f", location="3-5"), open_target="usb:3-5")
    _, dev, usb = generic(SETTINGS)
    backend = UsbBackend(
        SETTINGS,
        INFO,
        lambda: ScanResult(INFO.kind, (sibling, INFO)),
        "linux",
        lambda: usb,
        lambda: 17,
        key=INFO.keys[1],
    )
    backend.open()
    backend.close()
    usb.util.claim_interface.assert_called_once_with(dev, 3)


def test_configuration_changed_before_close_never_receives_driver() -> None:
    backend, dev, usb = generic(SETTINGS)
    backend.open()
    dev.ctrl_transfer.return_value = b"\x01"
    with pytest.raises(UsbError, match="restore"):
        backend.close()
    dev.attach_kernel_driver.assert_not_called()
    usb.util.dispose_resources.assert_called_once_with(dev)


@pytest.mark.parametrize("report", ["output", "feature"])
def test_numbered_partial_hid_report_keeps_id(report: str) -> None:
    driver = MagicMock()
    dev = driver.device.return_value
    dev.write.return_value = dev.send_feature_report.return_value = 3
    backend = HidBackend(
        HidSettings(report, 7, 4),
        HID,
        lambda: ScanResult(HID.kind, (HID,)),
        "win32",
        lambda: driver,
    )
    events = run(backend, SendRequest(1, b"ABCD"))
    assert [e.data for e in events if isinstance(e, Tx)] == [b"\x07AB"]
    assert ChannelError("usb.error.partial") in events


def test_identity_changes_between_selection_and_open() -> None:
    selected = replace(HID, keys=())
    other = replace(selected, system_name="Different")
    driver = MagicMock()
    backend = HidBackend(
        HidSettings(), selected, lambda: ScanResult(HID.kind, (other,)), "win32", lambda: driver
    )
    with pytest.raises(UsbError, match="missing"):
        backend.open()
    driver.device.assert_not_called()


def test_transient_open_is_one_shot() -> None:
    from protobench.application.connection_profiles import ChannelDraft
    from protobench.application.transport.channel_state import ChannelKindBook

    book = ChannelKindBook()
    book.set("abc", HID.kind)
    info = replace(HID, keys=())
    draft = ChannelDraft(HidSettings())
    for _ in range(2):
        book.set_device("abc", draft, info)
        assert book.device_for_open("abc") == (draft, info)
        assert book.device_for_open("abc") is None
        assert book.device("abc") == (draft, info)
    stable = replace(draft, device=HID.keys[0])
    book.set_device("abc", stable, HID)
    assert book.device_for_open("abc") == book.device_for_open("abc") == (stable, HID)
    book.forget("abc")
    assert book.device_for_open("abc") is None


@pytest.mark.parametrize("blocked", [True, False])
def test_presence_probe_cannot_freeze_close_or_unplug_on_failure(blocked: bool) -> None:
    started, release = Event(), Event()
    driver = MagicMock()

    def scan() -> ScanResult:
        if not started.is_set():
            started.set()
            return ScanResult(HID.kind, (HID,))
        if blocked:
            release.wait(4)
        raise OSError("scan error")

    backend = HidBackend(HidSettings("feature"), HID, scan, "win32", lambda: driver)
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, PerfCounterClock())
    worker.start()
    try:
        assert started.wait(1)
        assert not worker.join(0.85)
        worker.close()
        assert worker.join(0.4)
    finally:
        release.set()
        worker.close()
    driver.device.return_value.get_feature_report.assert_not_called()
    assert ChannelError("usb.error.missing") not in delivery.drain_control()


@pytest.mark.parametrize("fresh", [b"\x02", b"\x01", b"", None])
def test_restore_checks_device_after_release_despite_pyusb_cache(fresh: bytes | None) -> None:
    from importlib import import_module

    backend, dev, usb = generic(SETTINGS)
    driver = MagicMock()
    manager = import_module("usb.core")._ResourceManager(object(), driver)
    manager.handle = object()
    driver.get_configuration.return_value = SETTINGS.configuration
    config = next(iter(dev))
    config.index = 0
    dev.__getitem__.return_value = config
    dev.get_active_configuration.side_effect = lambda: manager.get_active_configuration(dev)

    def get_configuration(*args: object, **kwargs: object) -> bytes:
        usb.util.release_interface.assert_called_once_with(dev, SETTINGS.interface)
        if fresh is None:
            raise TimeoutError
        return fresh

    dev.ctrl_transfer.side_effect = get_configuration
    backend.open()
    dev.detach_kernel_driver.assert_called_once_with(SETTINGS.interface)
    # The resource manager still sees configuration 2 even after a change.
    driver.get_configuration.return_value = 1
    assert dev.get_active_configuration() is config
    driver.get_configuration.assert_called_once_with(manager.handle)
    if fresh == b"\x02":
        backend.close()
        dev.attach_kernel_driver.assert_called_once_with(SETTINGS.interface)
    else:
        with pytest.raises(UsbError, match="usb.error.restore"):
            backend.close()
        dev.attach_kernel_driver.assert_not_called()
    dev.ctrl_transfer.assert_called_once_with(0x80, 0x08, 0, 0, 1, timeout=SETTINGS.timeout_ms)
    usb.util.dispose_resources.assert_called_once_with(dev)


def test_failed_release_does_not_reattach_a_claimed_interface() -> None:
    backend, dev, usb = generic(SETTINGS)
    usb.util.release_interface.side_effect = OSError
    backend.open()
    with pytest.raises(UsbError, match="usb.error.restore"):
        backend.close()
    dev.attach_kernel_driver.assert_not_called()
    usb.util.dispose_resources.assert_called_once_with(dev)


def test_usb_location_only_remembers_serial_for_this_selection() -> None:
    from protobench.application.connection_profiles import ChannelDraft
    from protobench.application.transport.channel_state import ChannelKindBook
    from unit.test_usb_transports import cached_usb_scan

    book = ChannelKindBook()
    info, sibling = cached_usb_scan(4, 5).devices
    book.set("test", info.kind)
    draft = ChannelDraft(replace(SETTINGS, detach=False), device=info.keys[0])
    book.set_device("test", draft, info)
    location = book.usb_location("test")
    assert location is not None
    _, dev, usb = generic(SETTINGS)
    dev.serial_number = "ABC"

    def opened(scan: ScanResult) -> UsbBackend:
        backend = UsbBackend(
            replace(SETTINGS, detach=False),
            info,
            lambda: scan,
            "win32",
            lambda: usb,
            lambda: 17,
            key=draft.device,
            location=location,
        )
        backend.open()
        return backend

    opened(cached_usb_scan(4)).close()
    dev.serial_number = "OTHER"
    with pytest.raises(UsbError, match="missing"):
        opened(cached_usb_scan(4, 5))
    usb.util.claim_interface.assert_called_once()
    book.set_device("test", replace(draft, device=sibling.keys[0]), sibling)
    fresh = book.usb_location("test")
    assert fresh is not None and fresh is not location
    assert fresh.observe(cached_usb_scan(5, serial="OTHER").devices[0]) is not None
    assert location.observe(sibling) is None
    book.set("test", info.kind)
    assert book.usb_location("test") is None
    book.set_device("test", draft, info)
    explicit = book.usb_location("test")
    assert explicit and explicit.observe(cached_usb_scan(4, serial="OTHER").devices[0])
    book.forget("test")
    assert book.usb_location("test") is None


def test_republish_usb_location_cannot_bind_it_to_another_port() -> None:
    from protobench.application.connection_profiles import ChannelDraft
    from protobench.application.transport.channel_state import ChannelKindBook
    from unit.test_usb_transports import cached_usb_scan

    info, sibling = cached_usb_scan(4, 5).devices
    draft = ChannelDraft(replace(SETTINGS, detach=False), device=info.keys[0])
    book = ChannelKindBook()
    book.set("a", info.kind)
    book.set_device("a", draft, info)
    selected = book.usb_location("a")
    assert selected
    with pytest.raises(ValueError, match="device"):
        book.set_device("a", replace(draft, device=sibling.keys[0]), selected)
    assert book.device("a") == (draft, info)
