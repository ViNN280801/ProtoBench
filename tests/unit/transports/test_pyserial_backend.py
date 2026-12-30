"""PySerial adapter: every product setting, OS capabilities, cancellation and URLs."""

from __future__ import annotations

import queue
import socket
from dataclasses import replace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from protobench.domain.serial import SerialSettings
from protobench.domain.serial_capabilities import capabilities_for
from protobench.domain.transport import Chunk, ControlKind, ControlOp
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.infrastructure.transports.serial.backend import (
    CapabilityError,
    PySerialBackend,
    PySerialModule,
)


class FakeSocket:
    def __init__(self) -> None:
        self.timeouts: list[float] = []
        self.shutdown_calls = 0

    def settimeout(self, value: float) -> None:
        self.timeouts.append(value)

    def shutdown(self, _how: int) -> None:
        self.shutdown_calls += 1


class FakePort:
    def __init__(self) -> None:
        self.port = ""
        self.baudrate = 0
        self.bytesize = 0
        self.parity = ""
        self.stopbits = 0.0
        self.timeout: float | None = None
        self.write_timeout: float | None = None
        self.inter_byte_timeout: float | None = None
        self.xonxoff = False
        self.rtscts = False
        self.dsrdtr = False
        self.exclusive = True
        self.dtr = True
        self.rs485_mode: Any = None
        self.open_calls = 0
        self.close_calls = 0
        self.cancel_read_calls = 0
        self.cancel_write_calls = 0
        self.buffer_sizes: list[tuple[int, int]] = []
        self.reset_input_calls = 0
        self.reset_output_calls = 0
        self.flush_calls = 0
        self.breaks: list[float] = []
        self.writes: list[bytes] = []
        self.write_timeouts: list[float | None] = []
        self.next_read = b""
        self._rts = True
        self.rts_history: list[bool] = []
        self._socket = FakeSocket()
        self.cts = True
        self.dsr = False
        self.ri = True
        self.cd = False

    @property
    def rts(self) -> bool:
        return self._rts

    @rts.setter
    def rts(self, value: bool) -> None:
        self._rts = value
        self.rts_history.append(value)

    def open(self) -> None:
        self.open_calls += 1

    def close(self) -> None:
        self.close_calls += 1

    def read(self, _size: int) -> bytes:
        return self.next_read

    def write(self, data: bytes) -> int:
        self.writes.append(bytes(data))
        return len(data)

    def cancel_read(self) -> None:
        self.cancel_read_calls += 1

    def cancel_write(self) -> None:
        self.cancel_write_calls += 1

    def set_buffer_size(self, rx_size: int, tx_size: int) -> None:
        self.buffer_sizes.append((rx_size, tx_size))

    def reset_input_buffer(self) -> None:
        self.reset_input_calls += 1

    def reset_output_buffer(self) -> None:
        self.reset_output_calls += 1

    def flush(self) -> None:
        self.flush_calls += 1

    def send_break(self, duration: float) -> None:
        self.breaks.append(duration)


class FakeSerialModule:
    PARITY_NONE = "N"
    PARITY_EVEN = "E"
    PARITY_ODD = "O"
    PARITY_MARK = "M"
    PARITY_SPACE = "S"
    STOPBITS_ONE = 1.0
    STOPBITS_ONE_POINT_FIVE = 1.5
    STOPBITS_TWO = 2.0

    def __init__(self, port: FakePort) -> None:
        self.port = port
        self.urls: list[tuple[str, bool]] = []

    def serial_for_url(self, url: str, *, do_not_open: bool) -> FakePort:
        self.urls.append((url, do_not_open))
        self.port.port = url
        return self.port


def make_backend(
    settings: SerialSettings,
    platform: str = "win32",
) -> tuple[PySerialBackend, FakePort, FakeSerialModule]:
    port = FakePort()
    module = FakeSerialModule(port)
    backend = PySerialBackend(
        settings, lambda: cast(PySerialModule, module), platform=platform, clock=PerfCounterClock()
    )
    return backend, port, module


def test_every_native_windows_setting_reaches_pyserial() -> None:
    settings = SerialSettings(
        port="COM17",
        baudrate=123456,
        data_bits=5,
        parity="space",
        stop_bits="1.5",
        flow_control="rts_cts",
        initial_dtr=False,
        initial_rts=False,
        read_timeout_ms=17,
        write_timeout_ms=234,
        inter_byte_timeout_ms=9,
        rx_buffer_size=8192,
        tx_buffer_size=16384,
        flush_on_open=True,
        rs485_enabled=True,
        exclusive=True,
    )
    backend, port, module = make_backend(settings)

    backend.open()

    assert module.urls == [("COM17", True)]
    assert port.open_calls == 1
    assert port.baudrate == 123456 and port.bytesize == 5
    assert port.parity == module.PARITY_SPACE
    assert port.stopbits == module.STOPBITS_ONE_POINT_FIVE
    assert port.timeout == pytest.approx(0.017)
    assert port.write_timeout == pytest.approx(0.234)
    assert port.inter_byte_timeout == pytest.approx(0.009)
    assert port.rtscts is True and port.dsrdtr is False and port.xonxoff is False
    assert port.dtr is False and port.rts is False and port.exclusive is True
    assert port.buffer_sizes == [(8192, 16384)]
    assert port.reset_input_calls == 1 and port.reset_output_calls == 1
    rs485 = port.rs485_mode
    assert rs485.rts_level_for_tx is True and rs485.rts_level_for_rx is False
    assert rs485.delay_before_tx is None and rs485.delay_before_rx is None
    assert rs485.loopback is False

    port.next_read = b"ab"
    assert backend.read(2, 0.005) == Chunk(b"ab")
    assert port.timeout == pytest.approx(0.005)
    assert backend.write(b"xy", 0.02) == 2
    assert port.write_timeout == pytest.approx(0.02, abs=0.001) and port.writes == [b"xy"]
    backend.control(ControlOp(ControlKind.DTR, True))
    backend.control(ControlOp(ControlKind.RTS, True))
    backend.control(ControlOp(ControlKind.BREAK, duration_ms=300))
    assert cast(bool, port.dtr) and cast(bool, port.rts)
    assert port.breaks == [pytest.approx(0.3)]
    states = backend.line_states()
    assert (states.cts, states.dsr, states.ri, states.cd) == (True, False, True, False)
    backend.cancel()
    assert port.cancel_read_calls == 1 and port.cancel_write_calls == 1
    backend.close()
    assert port.close_calls == 1


def test_linux_custom_baud_exclusive_and_full_native_rs485() -> None:
    settings = SerialSettings(
        port="/dev/ttyUSB9",
        baudrate=234567,
        parity="mark",
        stop_bits="2",
        flow_control="xon_xoff",
        exclusive=False,
        rs485_enabled=True,
        rs485_rts_level_for_tx=False,
        rs485_rts_level_for_rx=True,
        rs485_delay_before_tx_ms=3,
        rs485_delay_after_tx_ms=4,
        rs485_loopback=True,
    )
    backend, port, _module = make_backend(settings, "linux")

    backend.open()

    assert port.baudrate == 234567 and port.exclusive is False
    assert port.xonxoff is True and port.rtscts is False and port.dsrdtr is False
    assert port.buffer_sizes == []
    rs485 = port.rs485_mode
    assert rs485.rts_level_for_tx is False and rs485.rts_level_for_rx is True
    assert rs485.delay_before_tx == pytest.approx(0.003)
    assert rs485.delay_before_rx == pytest.approx(0.004)
    assert rs485.loopback is True


def test_macos_rs485_uses_software_rts_and_cancellable_delays() -> None:
    settings = SerialSettings(
        port="/dev/cu.usbserial",
        rs485_enabled=True,
        rs485_rts_level_for_tx=False,
        rs485_rts_level_for_rx=True,
        rs485_delay_before_tx_ms=0,
        rs485_delay_after_tx_ms=0,
    )
    backend, port, _module = make_backend(settings, "darwin")
    backend.open()

    assert backend.write(b"z", 1.0) == 1
    assert port.rts is True and port.flush_calls == 1
    assert not hasattr(port, "rs485_mode") or port.rs485_mode is None


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_posix_one_point_five_stop_bits_are_refused_before_open(platform: str) -> None:
    backend, port, _module = make_backend(
        replace(
            SerialSettings(port="native", stop_bits="1.5"),
        ),
        platform,
    )
    with pytest.raises(CapabilityError) as found:
        backend.open()
    assert found.value.message_key == "serial.capability.stop_bits_posix"
    assert port.open_calls == 0


def test_windows_nonexclusive_open_is_refused_with_a_reason() -> None:
    backend, port, _module = make_backend(
        replace(
            SerialSettings(port="COM1", exclusive=False),
        )
    )
    with pytest.raises(CapabilityError) as found:
        backend.open()
    assert found.value.message_key == "serial.capability.exclusive_windows"
    assert port.open_calls == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"rs485_rts_level_for_tx": False},
        {"rs485_rts_level_for_rx": True},
        {"rs485_delay_before_tx_ms": 1},
        {"rs485_delay_after_tx_ms": 1},
        {"rs485_loopback": True},
    ],
)
def test_windows_rs485_restrictions_are_explicit(changes: dict[str, object]) -> None:
    settings = replace(SerialSettings(port="COM1", rs485_enabled=True), **cast(Any, changes))
    backend, _port, _module = make_backend(settings)
    with pytest.raises(CapabilityError) as found:
        backend.open()
    assert found.value.message_key == "serial.capability.rs485_windows"


@pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
def test_custom_xon_xoff_is_disabled_by_pyserial(platform: str) -> None:
    backend, _port, _module = make_backend(
        replace(
            SerialSettings(port="native", xon_byte=1),
        ),
        platform,
    )
    with pytest.raises(CapabilityError) as found:
        backend.open()
    assert found.value.message_key == "serial.capability.custom_xon_xoff"


def test_rs485_on_a_virtual_endpoint_is_not_silently_ignored() -> None:
    backend, _port, _module = make_backend(
        replace(
            SerialSettings(port="loop://", rs485_enabled=True),
        )
    )
    with pytest.raises(CapabilityError) as found:
        backend.open()
    assert found.value.message_key == "serial.capability.virtual_endpoint"


def test_rfc2217_and_socket_urls_and_write_timeout_are_supported() -> None:
    for url in ("rfc2217://192.0.2.10:4001", "socket://192.0.2.10:4001", "loop://"):
        backend, port, module = make_backend(
            replace(
                SerialSettings(port=url),
            )
        )
        backend.open()
        assert module.urls == [(url, True)]
        backend.write(b"a", 0.05)
        if url.startswith("rfc2217"):
            assert port._socket.timeouts[-1] == pytest.approx(0.05, abs=0.001)
        elif url.startswith("socket"):
            assert port.write_timeout == pytest.approx(0.05, abs=0.001)
        backend.cancel()
        if not url.startswith("loop"):
            assert port._socket.shutdown_calls == 1
        backend.close()


@pytest.mark.parametrize("scheme", ["socket", "rfc2217"])
def test_url_cancel_without_native_hooks(scheme: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # pyserial 3.5 network ports have a socket but no UART cancellation methods.
    monkeypatch.delattr(FakePort, "cancel_read")
    monkeypatch.delattr(FakePort, "cancel_write")
    backend, port, _ = make_backend(SerialSettings(port=f"{scheme}://127.0.0.1:4001"))
    shutdown = Mock()
    monkeypatch.setattr(port._socket, "shutdown", shutdown)
    backend.open()
    try:
        backend.cancel()
        shutdown.assert_called_once_with(socket.SHUT_RDWR)
        shutdown.side_effect = OSError("already disconnected")
        backend.cancel()
    finally:
        backend.close()
    assert port.close_calls == 1


@pytest.mark.parametrize("hook", ["cancel_read", "cancel_write"])
def test_url_shutdown_on_cancel_hook_error(hook: str, monkeypatch: pytest.MonkeyPatch) -> None:
    backend, port, _ = make_backend(SerialSettings(port="socket://127.0.0.1:4001"))
    monkeypatch.setattr(port, hook, Mock(side_effect=OSError("driver cancellation failed")))
    backend.open()
    try:
        with pytest.raises(OSError, match="driver cancellation failed"):
            backend.cancel()
        assert port._socket.shutdown_calls == 1
    finally:
        backend.close()


def test_loop_cancel_with_full_queue_still_cancels_write(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, port, _ = make_backend(SerialSettings(port="loop://"))
    monkeypatch.setattr(port, "cancel_read", Mock(side_effect=queue.Full))
    backend.open()
    try:
        backend.cancel()
        assert port.cancel_write_calls == 1
    finally:
        backend.close()


def test_native_cancel_error_is_not_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, port, _ = make_backend(SerialSettings(port="COM17"))
    monkeypatch.setattr(port, "cancel_read", Mock(side_effect=queue.Full))
    backend.open()
    try:
        with pytest.raises(queue.Full):
            backend.cancel()
        assert port._socket.shutdown_calls == 0
    finally:
        backend.close()


def test_capability_matrix_exposes_translation_reasons() -> None:
    windows = capabilities_for("win32", "COM1")
    linux = capabilities_for("linux", "/dev/ttyUSB0")
    mac = capabilities_for("darwin", "/dev/cu.test")
    virtual = capabilities_for("linux", "loop://")

    assert windows.stop_bits_15.supported and not linux.stop_bits_15.supported
    assert linux.stop_bits_15.reason_key == "serial.capability.stop_bits_posix"
    assert windows.buffers.supported and not linux.buffers.supported
    assert not windows.exclusive_false.supported
    assert windows.exclusive_false.reason_key == "serial.capability.exclusive_windows"
    assert linux.rs485_delays.supported and linux.rs485_loopback.supported
    assert not windows.rs485_delays.supported and not windows.rs485_loopback.supported
    assert mac.software_rs485 and mac.rs485_delays.supported and not mac.rs485_loopback.supported
    assert not virtual.rs485.supported
    assert not windows.custom_xon_xoff.supported


class AdvancingClock:
    def __init__(self) -> None:
        self.now = 0
        self.sleeps: list[float] = []

    def monotonic_ns(self) -> int:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += round(seconds * 1_000_000_000)


def test_turnaround_and_per_byte_delays_use_the_injected_clock() -> None:
    settings = SerialSettings(port="COM1", min_frame_gap_ms=5, byte_delay_ms=2)
    port = FakePort()
    module = FakeSerialModule(port)
    clock = AdvancingClock()
    backend = PySerialBackend(
        settings,
        lambda: cast(PySerialModule, module),
        platform="win32",
        clock=clock,
        sleep=clock.sleep,
    )
    backend.open()

    backend.write(b"ab", 1.0)
    backend.write(b"c", 1.0)

    assert port.writes == [b"a", b"b", b"c"]
    assert clock.sleeps == [pytest.approx(0.002), pytest.approx(0.005)]


@pytest.mark.parametrize(
    ("flow", "flags"),
    [
        ("none", (False, False, False)),
        ("rts_cts", (True, False, False)),
        ("dsr_dtr", (False, True, False)),
        ("xon_xoff", (False, False, True)),
    ],
)
def test_every_flow_control_mode_is_mapped(flow: str, flags: tuple[bool, bool, bool]) -> None:
    backend, port, _module = make_backend(
        replace(
            SerialSettings(port="COM1", flow_control=flow),
        )
    )
    backend.open()
    assert (port.rtscts, port.dsrdtr, port.xonxoff) == flags


def test_flush_on_open_can_be_disabled() -> None:
    backend, port, _module = make_backend(
        replace(
            SerialSettings(port="COM1", flush_on_open=False),
        )
    )
    backend.open()
    assert port.reset_input_calls == 0 and port.reset_output_calls == 0


def test_macos_software_rs485_applies_both_delays_and_rts_levels() -> None:
    settings = SerialSettings(
        port="/dev/cu.usbserial",
        rs485_enabled=True,
        rs485_rts_level_for_tx=False,
        rs485_rts_level_for_rx=True,
        rs485_delay_before_tx_ms=2,
        rs485_delay_after_tx_ms=3,
    )
    port = FakePort()
    module = FakeSerialModule(port)
    clock = AdvancingClock()
    backend = PySerialBackend(
        settings,
        lambda: cast(PySerialModule, module),
        platform="darwin",
        clock=clock,
        sleep=clock.sleep,
    )
    backend.open()
    port.rts_history.clear()

    assert backend.write(b"z", 1.0) == 1

    assert clock.sleeps == [pytest.approx(0.002), pytest.approx(0.003)]
    assert port.rts_history == [False, True]
    assert port.flush_calls == 1


def test_partial_writes_share_one_deadline_across_pyserial_calls() -> None:
    class SlowPort(FakePort):
        def __init__(self, clock: AdvancingClock) -> None:
            super().__init__()
            self.clock = clock
            self.write_timeouts: list[float | None] = []

        def write(self, data: bytes) -> int:
            self.write_timeouts.append(self.write_timeout)
            self.clock.sleep(0.015)
            self.writes.append(bytes(data))
            return 1

    clock = AdvancingClock()
    port = SlowPort(clock)
    module = FakeSerialModule(port)
    backend = PySerialBackend(
        SerialSettings(port="COM1"),
        lambda: cast(PySerialModule, module),
        platform="win32",
        clock=clock,
        sleep=clock.sleep,
    )
    backend.open()

    with pytest.raises(TimeoutError):
        backend.write(b"ab", 0.020)

    assert clock.now == 30_000_000
    assert port.write_timeouts[0] == pytest.approx(0.020)
    assert port.write_timeouts[1] == pytest.approx(0.005)
