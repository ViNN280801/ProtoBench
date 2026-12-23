"""Worker and native ownership boundaries. Every adapter and scan is synthetic."""

from __future__ import annotations

from concurrent.futures import Future
from dataclasses import replace
from threading import Event, Thread, current_thread
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from protobench.application.exchange import Exchange
from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.ports import UncertainWrite, WriteNotStarted
from protobench.application.transport.session import ChannelSession
from protobench.domain.devices import DeviceInfo, ScanResult, network_keys
from protobench.domain.model.protocol import Receive, Settings
from protobench.domain.receive import ReceivePlan
from protobench.domain.transport import (
    ChannelError,
    ChannelState,
    Frame,
    Rx,
    SendRequest,
    SessionEvent,
    SessionClosed,
    StateChanged,
    TransactionDone,
    TransactionSent,
    Tx,
    TxStatus,
)
from protobench.infrastructure.pcapng import packet
from protobench.infrastructure.transports import ethernet, native
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.infrastructure.transports.ethernet import (
    EthernetBackend,
    EthernetError,
    linux,
    pcap,
)
from protobench.infrastructure.transports.worker import ChannelWorker
from unit.test_channel_session import FakeClock
from unit.test_ethernet_backend import IFACE, KIND, LOCAL, RX, TX, VALUE


def _api() -> Mock:
    api = Mock()
    api.pcap_open_live.return_value = 42
    api.pcap_datalink.return_value = 1
    api.pcap_setnonblock.return_value = 0
    api.pcap_next_ex.return_value = 0
    api.pcap_sendpacket.return_value = 0
    api.getsockname.return_value = ("test0", 3, 0, 1, bytes.fromhex("001020304050"))
    api.send.return_value = len(TX)
    api.recvmsg.side_effect = TimeoutError()
    return api


def _backend(api: Mock, platform: str = "darwin", tier: int = 0) -> EthernetBackend:
    def acquire(name: str, info: DeviceInfo, promiscuous: bool) -> ethernet.Driver:
        if name == "linux":
            return linux.Packet(info, promiscuous, lambda: api)
        return pcap.Pcap(name, info, promiscuous, api)

    return EthernetBackend(
        VALUE, IFACE, IFACE.keys[tier], lambda: ScanResult(KIND, (IFACE,)), platform, acquire
    )


@pytest.mark.parametrize("platform", ["linux", "darwin"])
@pytest.mark.parametrize("response", [False, True])
@pytest.mark.parametrize("stage", ["cancel", "expiry", "encode_cancel", "encode_expiry"])
def test_abort_before_dispatch(
    monkeypatch: pytest.MonkeyPatch, platform: str, response: bool, stage: str
) -> None:
    api, clock = _api(), FakeClock()
    backend = _backend(api, platform)
    delivery = SessionDelivery(lambda _: None)
    events: list[SessionEvent] = []
    worker = ChannelWorker(lambda: backend, delivery, clock)
    native_time = 0.0

    def stop() -> None:
        nonlocal native_time
        if stage.endswith("cancel"):
            worker.cancel(1)
        else:
            native_time = 1.0
            clock.now += 1_000_000

    def observe(event: SessionEvent) -> None:
        events.append(event)
        if (
            isinstance(event, TransactionSent)
            and event.tx_id == 1
            and not stage.startswith("encode")
        ):
            stop()

    def encode(*args: object) -> bytes:
        stop()
        return TX

    delivery.observer = observe
    if stage.startswith("encode"):
        monkeypatch.setattr(ethernet, "encode_frame", encode)
        monkeypatch.setattr(ethernet, "time", SimpleNamespace(monotonic=lambda: native_time))
    backend.open()
    try:
        request = SendRequest(1, b"test", expect_response=response, timeout_ms=1)
        worker._send_attempt(backend, request, 1, 1)
        api.send.assert_not_called()
        api.pcap_sendpacket.assert_not_called()
        assert not any(isinstance(e, (Tx, Rx, ChannelError)) for e in events)
        (done,) = [e for e in events if isinstance(e, TransactionDone)]
        assert done.status == (TxStatus.CANCELLED if stage.endswith("cancel") else TxStatus.TIMEOUT)
        assert worker._active is None
        monkeypatch.undo()
        worker._send_attempt(backend, SendRequest(2, b"test"), 0, 1)
        assert [e.tx_id for e in events if isinstance(e, Tx)] == [2]
        assert api.send.call_count + api.pcap_sendpacket.call_count == 1
    finally:
        backend.close()


def test_linux_cancel_at_socket_boundary() -> None:
    api, cancelled = _api(), Event()
    api.settimeout.side_effect = lambda _: cancelled.set()
    backend = _backend(api, "linux")
    backend.open()
    try:
        with pytest.raises(WriteNotStarted) as exc:
            backend.write_interruptible(b"test", 1, cancelled.is_set)
        assert exc.value.cancelled
        api.send.assert_not_called()
    finally:
        backend.close()


def test_completed_send_cleanup_cannot_block_abandonment(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange cancellation AFTER a completed Future, when add_done_callback
    # would run on the caller instead of the background sender.
    ready, stop, closing, release, returned = (Event() for _ in range(5))
    owners: list[Thread] = []

    class Completed(Future[int]):
        def set_result(self, result: int) -> None:
            super().set_result(result)
            ready.set()

    def send(*args: object) -> int:
        stop.set()
        return 0

    def cancelled() -> bool:
        return stop.is_set() and ready.wait(1)

    def close(handle: int) -> None:
        owners.append(current_thread())
        closing.set()
        assert release.wait(3)

    def invoke() -> None:
        with pytest.raises(UncertainWrite):
            driver.send(TX, 1, cancelled)
        returned.set()

    api = _api()
    api.pcap_sendpacket.side_effect = send
    api.pcap_close.side_effect = close
    driver = pcap.Pcap("darwin", IFACE, False, api)
    monkeypatch.setattr(native, "Future", Completed)
    caller = Thread(target=invoke)
    caller.start()
    try:
        assert closing.wait(1)
        assert returned.wait(0.35) and owners != [caller]
    finally:
        release.set()
        caller.join(2)
        owners[0].join(2)
        driver.close()
    api.pcap_close.assert_called_once_with(42)


def test_reservation_disambiguates_shared_mac_only_with_positive_evidence() -> None:
    sibling = replace(IFACE, keys=network_keys(LOCAL, "test1"), open_target="test1")
    factory = Mock()
    factory.return_value.send.return_value = len(TX)
    rows: tuple[DeviceInfo, ...] = (sibling,)
    other = EthernetBackend(
        VALUE, sibling, sibling.keys[-1], lambda: ScanResult(KIND, rows), "darwin", factory
    )
    first = _backend(_api())
    first.open()
    try:
        with pytest.raises(EthernetError, match="ethernet.error.busy"):
            other.open()
        factory.assert_not_called()
        rows = (IFACE, sibling)
        other.open()
        assert other.write(b"test", 1) == 4
        factory.assert_called_once()
    finally:
        other.close()
        first.close()


def _open_session(tab: ChannelSession, *, denied: bool = False) -> None:
    opened, closed = Event(), Event()
    events: list[SessionEvent] = []

    def observe(event: SessionEvent) -> None:
        events.append(event)
        if isinstance(event, StateChanged) and event.state == ChannelState.OPEN:
            opened.set()
        if isinstance(event, SessionClosed):
            closed.set()

    tab.delivery.observer = observe
    tab.reconnect()
    if denied:
        assert closed.wait(0.5) and not opened.is_set()
        assert [e.code for e in events if isinstance(e, ChannelError)] == ["ethernet.error.busy"]
    else:
        assert opened.wait(1)
    tab.drain_control()
    assert tab.state == (ChannelState.CLOSED if denied else ChannelState.OPEN)


@pytest.mark.parametrize("action", ["close", "cancel", "expiry"])
def test_pcap_reservation_outlives_session_and_alias_changes(action: str) -> None:
    entered, release, closing, finish = (Event() for _ in range(4))
    senders: list[Thread] = []
    api = _api()

    def stalled(*args: object) -> int:
        senders.append(current_thread())
        entered.set()
        assert release.wait(5)
        return 0

    def close(handle: int) -> None:
        closing.set()
        assert finish.wait(5)

    def session(tier: int) -> ChannelSession:
        clock = PerfCounterClock()
        return ChannelSession(
            str(tier),
            lambda delivery: ChannelWorker(lambda: _backend(api, tier=tier), delivery, clock),
            clock,
        )

    api.pcap_sendpacket.side_effect = stalled
    api.pcap_close.side_effect = close
    first, alias = session(0), session(-1)
    _open_session(first)
    stopped = Event()
    first.delivery.observer = lambda e: stopped.set() if (isinstance(e, SessionClosed)) else None
    tx = first.send_manual(b"test")
    try:
        assert entered.wait(1)
        if action == "cancel":
            tx.cancel()
        elif action == "close":
            first.close()
        assert stopped.wait(1.5)
        first.drain_control()
        assert tx.status == (TxStatus.TIMEOUT if action == "expiry" else TxStatus.CANCELLED)
        for tab in (first, alias):
            _open_session(tab, denied=True)
        release.set()
        assert closing.wait(1)
        for tab in (alias, first):
            _open_session(tab, denied=True)
        assert api.pcap_open_live.call_count == api.pcap_sendpacket.call_count == 1
    finally:
        release.set()
        finish.set()
        first.close()
        alias.close()
        senders[0].join(2)
    api.pcap_close.assert_called_once_with(42)
    api.pcap_sendpacket.side_effect = None
    _open_session(alias)
    sent, closed = Event(), Event()

    def completed(event: SessionEvent) -> None:
        if isinstance(event, TransactionDone):
            sent.set()
        if isinstance(event, SessionClosed):
            closed.set()

    alias.delivery.observer = completed
    try:
        alias.send_manual(b"test")
        assert sent.wait(1)
        assert api.pcap_open_live.call_count == api.pcap_sendpacket.call_count == 2
    finally:
        alias.close()
        assert closed.wait(1)


@pytest.mark.parametrize("suffix", [False, True])
def test_idle_empty_frames_keep_capture_order(suffix: bool) -> None:
    clock = FakeClock()
    exchange = Exchange("fake")
    exchange.configure(KIND, False)
    sink = Mock()
    exchange.set_sink("pcapng", sink)
    delivery = SessionDelivery(lambda _: None)
    events: list[SessionEvent] = []

    def observe(event: SessionEvent) -> None:
        exchange.post(event)
        events.append(event)

    delivery.observer = observe
    worker = ChannelWorker(lambda: backend, delivery, clock)
    driver = Mock()
    driver.send.return_value = len(TX)
    frames = [RX, RX[:14], RX[:14]]
    if suffix:
        frames.extend([RX[:14] + b"z", RX[:14]])
    driver.receive.side_effect = list(frames)
    backend = EthernetBackend(
        VALUE,
        IFACE,
        IFACE.keys[0],
        lambda: ScanResult(KIND, (IFACE,)),
        "linux",
        Mock(return_value=driver),
    )
    backend.open()
    try:
        plan = ReceivePlan(Settings(receive=Receive("idle", gap_ms=5)))
        request = SendRequest(41, b"test", expect_response=True, timeout_ms=30, receive=plan)
        worker._send_attempt(backend, request, 0, 1)
        stamps = [0]
        for _ in frames:
            clock.now += 1_000_000
            stamps.append(clock.now)
            chunk = backend.read(65536, 0)
            assert chunk is not None
            worker._receive(chunk, clock.now, worker._active)
        clock.now += 5_000_000
        worker._expire_active(backend)
    finally:
        backend.close()

    records = exchange.since(0).records
    assert [r.raw for r in records] == [TX, *frames]
    assert [r.mono_ns for r in records] == stamps and all(r.delta >= 0 for r in records)
    assert [args.args[0] for args in sink.offer.call_args_list] == list(records)
    for record in records:
        assert packet(record)[28 : 28 + len(record.raw)] == record.raw
    (done,) = [e for e in events if isinstance(e, TransactionDone)]
    (logical,) = [e for e in events if isinstance(e, Frame)]
    assert done.status == TxStatus.ANSWERED and done.response == (b"testz" if suffix else b"test")
    last = 4 if suffix else 1
    assert done.received_at_ns == logical.t_ns == stamps[last]
    assert [i for i, r in enumerate(records) if r.tx_ref == 41] == [0, last]


def test_idle_header_flood_fails_closed_without_dropping_received_packets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from protobench.infrastructure.transports import worker as channel
    from protobench.domain.network import NetworkError
    from protobench.domain.transport import Chunk

    monkeypatch.setattr(channel, "MAX_IDLE_HEADERS", 2, raising=False)
    clock = FakeClock()
    backend = _backend(_api())
    delivery = SessionDelivery(lambda _: None)
    events: list[SessionEvent] = []
    delivery.observer = events.append
    worker = ChannelWorker(lambda: backend, delivery, clock)
    backend.open()
    try:
        plan = ReceivePlan(Settings(receive=Receive("idle", gap_ms=5)))
        request = SendRequest(1, b"test", expect_response=True, timeout_ms=30, receive=plan)
        worker._send_attempt(backend, request, 0, 1)
        worker._receive(Chunk(b"test", wire=RX), 1, worker._active)
        empty = Chunk(b"", wire=RX[:14])
        for i in (2, 3):
            worker._receive(empty, i, worker._active)
        with pytest.raises(NetworkError, match="ethernet.error.idle_overflow") as exc:
            worker._receive(empty, 4, worker._active)
        assert exc.value.permanent
        assert [e.data for e in events if isinstance(e, Rx)] == [RX, *([RX[:14]] * 3)]
        assert not any(isinstance(e, TransactionDone) for e in events)
    finally:
        backend.close()


def test_failed_close_retains_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    # This synthetic driver never releases the target. Isolate its registry.
    monkeypatch.setattr(native, "_owners", set())
    api = _api()
    api.pcap_close.side_effect = OSError()
    backend = _backend(api)
    backend.open()
    with pytest.raises(OSError):
        backend.close()
    backend.close()
    with pytest.raises(EthernetError, match="ethernet.error.busy"):
        _backend(api, tier=-1).open()
    assert api.pcap_close.call_count == api.pcap_open_live.call_count == 1


@pytest.mark.parametrize("helper", [False, True])
def test_pcap_cancel_before_entry_retains_handle(helper: bool) -> None:
    api = _api()
    driver = pcap.Pcap("darwin", IFACE, False, api)
    owner = current_thread()
    try:
        with pytest.raises(WriteNotStarted) as error:
            driver.send(TX, 1, lambda: (current_thread() is not owner) == helper)
        assert error.value.cancelled
        api.pcap_sendpacket.assert_not_called()
        assert driver.send(TX, 1) == len(TX)
    finally:
        driver.close()
    api.pcap_close.assert_called_once_with(42)


def test_cancelled_backend_is_known_unstarted() -> None:
    api = _api()
    backend = _backend(api)
    backend.open()
    backend.cancel()
    try:
        with pytest.raises(WriteNotStarted) as error:
            backend.write_interruptible(b"test", 1, lambda: False)
        assert error.value.cancelled
        api.pcap_sendpacket.assert_not_called()
    finally:
        backend.close()


@pytest.mark.parametrize("during", [False, True])
def test_linux_expiry_at_socket_boundary(monkeypatch: pytest.MonkeyPatch, during: bool) -> None:
    api = _api()
    driver = linux.Packet(IFACE, False, lambda: api)
    times = iter([0.0, 1.0 if during else 2.0, 2.0])
    monkeypatch.setattr(linux, "time", SimpleNamespace(monotonic=lambda: next(times)))
    try:
        with pytest.raises(WriteNotStarted) as error:
            driver.send(TX, 2)
        assert not error.value.cancelled
        api.send.assert_not_called()
        assert api.settimeout.call_count == int(during)
    finally:
        driver.close()


def test_cancel_at_retry_leaves_next_queued_request_usable() -> None:
    clock, api = FakeClock(), _api()
    finished, release = Event(), Event()
    delivery = SessionDelivery(lambda _: None)
    events: list[SessionEvent] = []

    def tick(*args: object) -> None:
        if not clock.now:
            clock.now = 100_000_000
        elif finished.is_set():
            release.wait(2)
        raise TimeoutError

    def observe(event: SessionEvent) -> None:
        events.append(event)
        if isinstance(event, TransactionSent) and event.attempt == 2:
            worker.cancel(event.tx_id)
        if isinstance(event, TransactionDone) and event.tx_id == 2:
            finished.set()

    api.recvmsg.side_effect = tick
    delivery.observer = observe
    worker = ChannelWorker(lambda: _backend(api, "linux"), delivery, clock)
    worker.submit(SendRequest(1, b"test", expect_response=True, timeout_ms=100, retries=2))
    worker.submit(SendRequest(2, b"next"))
    worker.start()
    try:
        assert finished.wait(2)
    finally:
        worker.close()
        release.set()
        assert worker.join(2)
    assert [(e.tx_id, e.status) for e in events if isinstance(e, TransactionDone)] == [
        (1, TxStatus.CANCELLED),
        (2, TxStatus.SENT),
    ]
    assert [args.args[0] for args in api.send.call_args_list] == [TX, TX[:14] + b"next"]
    assert [e.tx_id for e in events if isinstance(e, Tx)] == [1, 2]


def test_failed_abandoned_close_keeps_target_but_not_other_interfaces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(native, "_owners", set())
    api, stop = _api(), Event()
    senders: list[Thread] = []

    def cancel_in_driver(*args: object) -> int:
        senders.append(current_thread())
        stop.set()
        return 0

    api.pcap_sendpacket.side_effect = cancel_in_driver
    api.pcap_close.side_effect = OSError()
    backend = _backend(api)
    backend.open()
    try:
        with pytest.raises(UncertainWrite):
            backend.write_interruptible(b"test", 1, stop.is_set)
    finally:
        backend.close()
        senders[0].join(2)
    api.pcap_close.assert_called_once_with(42)
    with pytest.raises(EthernetError, match="ethernet.error.busy"):
        _backend(api, tier=-1).open()

    # A system identity still denotes the reserved adapter after a rename.
    mac = "00:10:20:30:40:51"
    other = replace(
        IFACE,
        keys=network_keys(mac, "test0"),
        open_target="test1",
        properties=(replace(IFACE.properties[0], value=mac),),
    )

    def create(info: DeviceInfo) -> EthernetBackend:
        return EthernetBackend(
            VALUE, info, info.keys[-1], lambda: ScanResult(KIND, (info,)), "darwin", Mock()
        )

    with pytest.raises(EthernetError, match="ethernet.error.busy"):
        create(other).open()
    different = create(replace(other, keys=network_keys(mac, "test1")))
    different.open()
    different.close()


def test_pcap_cancel_while_sender_awaits_dispatch() -> None:
    owner, api = current_thread(), _api()
    blocked, release = Event(), Event()
    senders: list[Thread] = []
    driver = pcap.Pcap("darwin", IFACE, False, api)

    def cancelled() -> bool:
        if current_thread() is owner:
            return blocked.is_set()
        senders.append(current_thread())
        blocked.set()
        release.wait(3)
        return False

    try:
        with pytest.raises(WriteNotStarted) as error:
            driver.send(TX, 1, cancelled)
        assert error.value.cancelled
    finally:
        release.set()
        senders[0].join(2)
        driver.close()
    api.pcap_sendpacket.assert_not_called()
    api.pcap_close.assert_called_once_with(42)


def test_driver_error_is_reported_and_closed_once() -> None:
    api = _api()
    api.pcap_sendpacket.side_effect = OSError()
    backend = _backend(api)
    backend.open()
    try:
        with pytest.raises(EthernetError, match="ethernet.error.write"):
            backend.write(b"test", 1)
    finally:
        backend.close()
    with pytest.raises(EthernetError, match="ethernet.error.missing"):
        backend.write(b"test", 1)
    api.pcap_close.assert_called_once_with(42)


def _local_interface(name: str, mac: str, index: str) -> DeviceInfo:
    from protobench.domain.devices import Prop

    return DeviceInfo(
        KIND,
        network_keys(mac, name),
        name,
        name,
        properties=(
            Prop("identity", "mac", mac, "fake"),
            Prop("identity", "if_index", index, "fake"),
        ),
    )


@pytest.mark.parametrize("platform", ["linux", "darwin"])
@pytest.mark.parametrize("identity", ["both", "index", "mac", "recycled"])
def test_renamed_interface_waits_for_actual_close(platform: str, identity: str) -> None:
    mac = "02:10:20:30:40:50"
    original = _local_interface("test0", mac, "17" if identity != "mac" else "")
    moved = _local_interface(
        "test1",
        "02:10:20:30:40:51" if identity == "index" else mac,
        "" if identity == "mac" else "17",
    )
    assert len(original.keys) == 1 and original.keys[0].tier == "os_id"
    rows: tuple[DeviceInfo, ...] = (moved,)
    if identity == "recycled":
        rows = (moved, _local_interface("test0", mac, "21"))
    api = _api()
    api.getsockname.return_value = ("test0", 3, 0, 1, bytes.fromhex("021020304050"))
    closing, release, cancelled = Event(), Event(), Event()
    owners: list[Thread] = []

    def block_close(*args: object) -> None:
        owners.append(current_thread())
        closing.set()
        assert release.wait(3)

    def abandon(*args: object) -> int:
        cancelled.set()
        return 0

    def factory(os: str, info: DeviceInfo, promiscuous: bool) -> ethernet.Driver:
        if os == "linux":
            return linux.Packet(info, promiscuous, lambda: api)
        return pcap.Pcap(os, info, promiscuous, api)

    api.close.side_effect = block_close
    api.pcap_close.side_effect = block_close
    api.pcap_sendpacket.side_effect = abandon
    first = EthernetBackend(
        VALUE, original, original.keys[0], lambda: ScanResult(KIND, (original,)), platform, factory
    )
    second_factory = Mock()
    second = EthernetBackend(
        VALUE, moved, moved.keys[0], lambda: ScanResult(KIND, rows), platform, second_factory
    )
    first.open()
    try:
        if platform == "linux":
            Thread(target=first.close).start()
        else:
            with pytest.raises(UncertainWrite):
                first.write_interruptible(b"test", 1, cancelled.is_set)
            first.close()
        assert closing.wait(1)
        with pytest.raises(EthernetError, match="ethernet.error.busy"):
            second.open()
        second_factory.assert_not_called()
    finally:
        release.set()
        second.close()
        owners[0].join(2)
    second.open()
    second.close()
    second_factory.assert_called_once()


@pytest.mark.parametrize("index", ["", "17"])
def test_separate_local_mac_interfaces_need_current_distinct_rows(index: str) -> None:
    mac = "02:10:20:30:40:50"
    original = _local_interface("test0", mac, index)
    second = _local_interface("test1", mac, "18" if index else "")
    rows: tuple[DeviceInfo, ...] = (second,)
    first = EthernetBackend(
        VALUE, original, original.keys[0], lambda: ScanResult(KIND, (original,)), "linux", Mock()
    )
    factory = Mock()
    other = EthernetBackend(
        VALUE, second, second.keys[0], lambda: ScanResult(KIND, rows), "linux", factory
    )
    first.open()
    try:
        with pytest.raises(EthernetError, match="ethernet.error.busy"):
            other.open()
        if index:
            rows = (second, _local_interface("test0", mac, "19"))
            with pytest.raises(EthernetError, match="ethernet.error.busy"):
                other.open()
        rows = (second, original)
        other.open()
        factory.assert_called_once()
    finally:
        first.close()
        other.close()


@pytest.mark.parametrize("platform", ["linux", "darwin"])
@pytest.mark.parametrize("failure", ["allocation", "setup", "cleanup"])
def test_target_release_requires_confirmed_rollback(
    platform: str, failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(native, "_owners", set())
    api = _api()
    close = api.close if platform == "linux" else api.pcap_close
    if failure == "cleanup":
        close.side_effect = OSError()
    api.pcap_datalink.return_value = 0
    api.bind.side_effect = OSError()
    if failure == "allocation":
        api.pcap_open_live.return_value = None

    def allocate() -> Mock:
        if failure == "allocation":
            raise OSError
        return api

    def factory(os: str, info: DeviceInfo, promiscuous: bool) -> ethernet.Driver:
        if os == "linux":
            return linux.Packet(info, promiscuous, allocate)
        return pcap.Pcap(os, info, promiscuous, api)

    backend = EthernetBackend(
        VALUE, IFACE, IFACE.keys[0], lambda: ScanResult(KIND, (IFACE,)), platform, factory
    )
    with pytest.raises(EthernetError) as error:
        backend.open()
    backend.close()
    backend.close()
    assert close.call_count == int(failure != "allocation")
    fresh = _api()
    contender = _backend(fresh, platform, tier=-1)
    try:
        if failure == "cleanup":
            with pytest.raises(EthernetError, match="ethernet.error.busy"):
                contender.open()
            assert error.value.permanent and error.value.message_key == "ethernet.error.cleanup"
            fresh.pcap_open_live.assert_not_called()
            fresh.bind.assert_not_called()
        else:
            contender.open()
    finally:
        contender.close()


def test_close_during_factory_never_opens_adapter() -> None:
    entered, release = Event(), Event()
    scan = Mock(return_value=ScanResult(KIND, (IFACE,)))
    acquire = Mock()
    events: list[SessionEvent] = []
    delivery = SessionDelivery(lambda _: None)
    delivery.observer = events.append

    def factory() -> EthernetBackend:
        entered.set()
        assert release.wait(3)
        return EthernetBackend(
            replace(VALUE, promiscuous=True), IFACE, IFACE.keys[0], scan, "linux", acquire
        )

    worker = ChannelWorker(factory, delivery, FakeClock())
    worker.start()
    try:
        assert entered.wait(2)
        worker.close()
    finally:
        release.set()
        assert worker.join(2)

    scan.assert_not_called()
    acquire.assert_not_called()
    assert events == [
        StateChanged(ChannelState.OPENING),
        StateChanged(ChannelState.CLOSED),
        SessionClosed(),
    ]


@pytest.mark.parametrize("mode", ["raw", "message", "idle"])
@pytest.mark.parametrize("fail", [False, True])
def test_late_packet_precedes_retry(monkeypatch: pytest.MonkeyPatch, mode: str, fail: bool) -> None:
    from protobench.application import exchange as log

    class Clock(FakeClock):
        def monotonic_ns(self) -> int:
            self.now += 10_000
            return self.now

    clock = Clock()
    # Use the same time base for worker packets and Exchange state records.
    monkeypatch.setattr(
        log, "time", SimpleNamespace(monotonic_ns=clock.monotonic_ns, time_ns=lambda: clock.now)
    )
    exchange = Exchange("fake")
    exchange.configure(KIND, False)
    sink = Mock()
    exchange.set_sink("pcapng", sink)
    delivery = SessionDelivery(lambda _: None)
    events: list[SessionEvent] = []
    driver = Mock()
    driver.send.side_effect = [len(TX), OSError() if fail else len(TX)]
    late = RX[:14] + b"late"
    pending = [RX[:14] + b"x", RX[:14]] if mode == "idle" else []
    incoming = iter([*pending, late, RX])

    def receive(timeout: float) -> bytes | None:
        frame = next(incoming, None)
        if frame == late:
            clock.now += 4_000_000 if pending else 50_000_000
        elif frame in pending:
            clock.now = 47_000_000 if frame == pending[0] else 48_000_000
        elif frame is None:
            clock.now += 5_000_000
        return frame

    def observe(event: SessionEvent) -> None:
        exchange.post(event)
        events.append(event)
        if isinstance(event, TransactionDone) and event.status == TxStatus.ANSWERED:
            worker.close()

    delivery.observer = observe
    driver.receive.side_effect = receive
    backend = EthernetBackend(
        VALUE,
        IFACE,
        IFACE.keys[0],
        lambda: ScanResult(KIND, (IFACE,)),
        "linux",
        Mock(return_value=driver),
    )
    worker = ChannelWorker(lambda: backend, delivery, clock)
    plan = ReceivePlan(Settings(), message=True) if mode == "message" else None
    if mode == "idle":
        plan = ReceivePlan(Settings(receive=Receive("idle", gap_ms=5)))
    worker.submit(
        SendRequest(41, b"test", expect_response=True, timeout_ms=50, retries=1, receive=plan)
    )
    worker.start()
    try:
        assert worker.join(2)
    finally:
        worker.close()
        assert worker.join(2)

    records = exchange.since(0).records
    physical = [r for r in records if not r.event]
    replies = [] if fail else [TX, RX]
    assert [r.raw for r in physical] == [TX, *pending, late, *replies]
    assert [r.tx_ref for r in physical] == [
        41,
        *([None] * (len(pending) + 1)),
        *([41] * len(replies)),
    ]
    assert [args.args[0] for args in sink.offer.call_args_list] == list(records)
    assert all(r.delta >= 0 for r in records)
    for r in physical:
        assert packet(r)[28 : 28 + len(r.raw)] == r.raw
    (done,) = [e for e in events if isinstance(e, TransactionDone)]
    assert done.status == (TxStatus.ERROR if fail else TxStatus.ANSWERED)
    assert done.response == (None if fail else b"test")
    assert done.received_at_ns == (None if fail else physical[-1].mono_ns)
    assert driver.send.call_count == 2
    driver.close.assert_called_once()


def test_close_before_open_returns_suppresses_open_event() -> None:
    delivery = SessionDelivery(lambda _: None)
    driver = Mock()
    backend = EthernetBackend(
        VALUE,
        IFACE,
        IFACE.keys[0],
        lambda: ScanResult(KIND, (IFACE,)),
        "linux",
        Mock(return_value=driver),
    )
    worker = ChannelWorker(lambda: backend, delivery, FakeClock())
    opened = backend.open

    def open_then_close() -> None:
        opened()
        worker.close()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(backend, "open", open_then_close)
        worker.start()
        assert worker.join(2)
    assert delivery.drain_control() == (
        StateChanged(ChannelState.OPENING),
        StateChanged(ChannelState.CLOSED),
        SessionClosed(),
    )
    driver.close.assert_called_once()
