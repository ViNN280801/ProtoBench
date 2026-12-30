"""Scheduled sends request high resolution only during the final deadline wait."""

from __future__ import annotations

import ctypes
import queue
import threading
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from protobench.application.transport.delivery import SessionDelivery
from protobench.domain.transport import SendRequest, TransactionDone, TxStatus
from protobench.infrastructure.transports.worker import ChannelWorker
from unit.test_channel_session import FakeClock
from unit.test_channel_worker import FakeBackend


@pytest.fixture
def winmm(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Mock:
    from protobench.infrastructure.transports import timing

    dll = Mock()
    dll.timeBeginPeriod.return_value = dll.timeEndPeriod.return_value = 0
    version = SimpleNamespace(major=10, minor=0, build=19041)
    monkeypatch.setattr(
        timing, "sys", SimpleNamespace(platform="win32", getwindowsversion=lambda: version)
    )
    loader = Mock(return_value=dll)
    monkeypatch.setattr(ctypes, "WinDLL", loader, raising=False)
    timing._period_api.cache_clear()
    request.addfinalizer(timing._period_api.cache_clear)
    return dll


def test_nested_periods_are_balanced_on_exception(winmm: Mock) -> None:
    from protobench.infrastructure.transports import timing

    with pytest.raises(ValueError, match="cancel"):
        with timing.scheduled_wait():
            with timing.scheduled_wait():
                raise ValueError("cancel")
    assert winmm.mock_calls == [
        call.timeBeginPeriod(1),
        call.timeBeginPeriod(1),
        call.timeEndPeriod(1),
        call.timeEndPeriod(1),
    ]
    for function in (winmm.timeBeginPeriod, winmm.timeEndPeriod):
        assert function.argtypes == (ctypes.c_uint,)
        assert function.restype is ctypes.c_uint


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_unsupported_system_never_loads_winmm(
    winmm: Mock, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    from protobench.infrastructure.transports import timing

    version = Mock(return_value=SimpleNamespace(major=10, minor=0, build=18363))
    loader = Mock()
    monkeypatch.setattr(ctypes, "WinDLL", loader)
    monkeypatch.setattr(
        timing, "sys", SimpleNamespace(platform=platform, getwindowsversion=version)
    )
    with timing.scheduled_wait():
        pass
    if platform != "win32":
        version.assert_not_called()
    loader.assert_not_called()
    winmm.timeBeginPeriod.assert_not_called()


def test_missing_api_does_not_block_the_wait(
    winmm: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.infrastructure.transports import timing

    loader = Mock(side_effect=OSError("unavailable"))
    monkeypatch.setattr(ctypes, "WinDLL", loader)
    with timing.scheduled_wait():
        loader.assert_called_once_with("winmm.dll", winmode=0x800)
    winmm.timeBeginPeriod.assert_not_called()


@pytest.mark.parametrize("failure", [97, OSError("unavailable")])
def test_failed_begin_never_releases_a_foreign_request(
    winmm: Mock, failure: int | OSError
) -> None:
    from protobench.infrastructure.transports import timing

    winmm.timeBeginPeriod.side_effect = [failure]
    with timing.scheduled_wait():
        winmm.timeBeginPeriod.assert_called_once_with(1)
    winmm.timeEndPeriod.assert_not_called()


@pytest.mark.parametrize("failure", [97, OSError("unavailable")])
def test_release_failure_preserves_original_exception(
    winmm: Mock, failure: int | OSError, caplog: pytest.LogCaptureFixture
) -> None:
    from protobench.infrastructure.transports import timing

    winmm.timeEndPeriod.side_effect = [failure]
    with pytest.raises(ValueError, match="cancel"):
        with timing.scheduled_wait():
            raise ValueError("cancel")
    winmm.timeEndPeriod.assert_called_once_with(1)
    assert "timeEndPeriod" in caplog.text


def test_worker_releases_before_write_and_idle_read(winmm: Mock) -> None:
    clock = FakeClock()
    states: list[tuple[str, int]] = []

    def record(phase: str) -> None:
        held = winmm.timeBeginPeriod.call_count - winmm.timeEndPeriod.call_count
        states.append((phase, held))

    def sleep(delay: float) -> None:
        record("sleep")
        clock.now += round(delay * 1e9)

    class Backend(FakeBackend):
        def write(self, data: bytes, timeout_s: float) -> int:
            record("write")
            return len(data)

        def read(self, max_bytes: int, timeout_s: float) -> None:
            record("read")
            worker.close()

    delivery = SessionDelivery(lambda _lane: None)
    worker = ChannelWorker(Backend, delivery, clock, sleep=sleep)
    worker.submit(SendRequest(1, b"plain"))
    worker.submit(SendRequest(2, b"expired", at_ns=0))
    worker.submit(SendRequest(3, b"timed", at_ns=500_000))
    worker.start()
    assert worker.join(2)
    assert states == [("write", 0), ("write", 0), ("sleep", 1), ("write", 0), ("read", 0)]
    assert winmm.mock_calls == [call.timeBeginPeriod(1), call.timeEndPeriod(1)]
    sent = [e for e in delivery.drain_control() if isinstance(e, TransactionDone)]
    assert [e.status for e in sent] == [TxStatus.SENT] * 3
    assert sent[-1].sent_at_ns == 500_000


def test_worker_cancel_during_timed_queue_wait_releases_clock(
    winmm: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, backend = FakeClock(), FakeBackend()
    delivery = SessionDelivery(lambda _lane: None)
    worker = ChannelWorker(lambda: backend, delivery, clock)
    worker.submit(SendRequest(5, b"timed", at_ns=105_000_000))
    original = worker._commands.get
    held: list[bool] = []

    def get(block: bool = True, timeout: float | None = None) -> object:
        if timeout is not None:
            held.append(winmm.timeBeginPeriod.called)
            if clock.now < 100_000_000:
                clock.now += 50_000_000
                raise queue.Empty
            worker.cancel(5)
            worker.close()
        return original(block, timeout)

    commands = Mock(wraps=worker._commands)
    commands.get.side_effect = get
    monkeypatch.setattr(worker, "_commands", commands)
    worker.start()
    assert worker.join(2)
    assert held == [False, False, True]
    assert backend.writes == []
    assert winmm.mock_calls == [call.timeBeginPeriod(1), call.timeEndPeriod(1)]
    done = [e for e in delivery.drain_control() if isinstance(e, TransactionDone)]
    assert [e.status for e in done] == [TxStatus.CANCELLED]


@pytest.mark.parametrize("shutdown", [True, False])
def test_real_command_queue_interrupts_a_scheduled_wait(winmm: Mock, shutdown: bool) -> None:
    acquired = threading.Event()
    released = threading.Event()

    def begin(period: int) -> int:
        acquired.set()
        return 0

    def end(period: int) -> int:
        released.set()
        return 0

    winmm.timeBeginPeriod.side_effect = begin
    winmm.timeEndPeriod.side_effect = end
    backend = FakeBackend()
    delivery = SessionDelivery(lambda _lane: None)
    # Keep the deadline in the future until the command interrupts the wait.
    worker = ChannelWorker(lambda: backend, delivery, FakeClock())
    worker.submit(SendRequest(1, b"timed", at_ns=5_000_000))
    worker.start()
    try:
        assert acquired.wait(2)
        if shutdown:
            worker.close()
        else:
            worker.cancel(1)
        assert released.wait(2)
    finally:
        worker.close()
        assert worker.join(2)
    assert backend.writes == []
    assert winmm.mock_calls == [call.timeBeginPeriod(1), call.timeEndPeriod(1)]
    done = [e for e in delivery.drain_control() if isinstance(e, TransactionDone)]
    assert [e.status for e in done] == [TxStatus.CANCELLED]
