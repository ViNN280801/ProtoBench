"""A small Backend port over pyserial 3.5, including OS-specific capabilities."""

from __future__ import annotations

import math
import queue
import socket
import threading
from collections.abc import Callable
from types import ModuleType
from typing import Any, Protocol, cast

from protobench_transports.backends import drivers
from protobench_transports.ports import Clock
from protobench_transports.serial_settings import SerialSettings
from protobench_transports.serial_capabilities import capabilities_for, serial_capability_reason
from protobench_transports.transport import Chunk, ControlKind, ControlOp, LineStates
from protobench_transports.clock import PerfCounterClock


class CapabilityError(ValueError):
    def __init__(self, message_key: str) -> None:
        super().__init__(message_key)
        self.message_key = message_key


class RS485Mode:
    """Duck-typed value accepted by pyserial's native ``rs485_mode`` property."""

    def __init__(
        self,
        *,
        rts_level_for_tx: bool,
        rts_level_for_rx: bool,
        loopback: bool,
        delay_before_tx: float | None,
        delay_before_rx: float | None,
    ) -> None:
        self.rts_level_for_tx = rts_level_for_tx
        self.rts_level_for_rx = rts_level_for_rx
        self.loopback = loopback
        self.delay_before_tx = delay_before_tx
        self.delay_before_rx = delay_before_rx


class PySerialPort(Protocol):
    port: str
    baudrate: int
    bytesize: int
    parity: str
    stopbits: float
    timeout: float | None
    write_timeout: float | None
    inter_byte_timeout: float | None
    xonxoff: bool
    rtscts: bool
    dsrdtr: bool
    exclusive: bool
    dtr: bool
    rts: bool
    rs485_mode: RS485Mode | None
    cts: bool
    dsr: bool
    ri: bool
    cd: bool

    def open(self) -> None: ...

    def close(self) -> None: ...

    def read(self, size: int) -> bytes: ...

    def write(self, data: bytes) -> int: ...

    def cancel_read(self) -> None: ...

    def cancel_write(self) -> None: ...

    def set_buffer_size(self, rx_size: int, tx_size: int) -> None: ...

    def reset_input_buffer(self) -> None: ...

    def reset_output_buffer(self) -> None: ...

    def flush(self) -> None: ...

    def send_break(self, duration: float) -> None: ...


class PySerialModule(Protocol):
    @property
    def PARITY_NONE(self) -> str: ...

    @property
    def PARITY_EVEN(self) -> str: ...

    @property
    def PARITY_ODD(self) -> str: ...

    @property
    def PARITY_MARK(self) -> str: ...

    @property
    def PARITY_SPACE(self) -> str: ...

    @property
    def STOPBITS_ONE(self) -> float: ...

    @property
    def STOPBITS_ONE_POINT_FIVE(self) -> float: ...

    @property
    def STOPBITS_TWO(self) -> float: ...

    def serial_for_url(self, url: str, *, do_not_open: bool) -> PySerialPort: ...


class PySerialBackend:
    """Applies every setting in the worker thread; only ``cancel`` is callable elsewhere."""

    def __init__(
        self,
        settings: SerialSettings,
        load_serial: Callable[[], PySerialModule | ModuleType] = drivers.load_serial,
        *,
        platform: str,
        clock: Clock | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._settings = settings
        self._load_serial = load_serial
        self._platform = platform
        self._capabilities = capabilities_for(platform, settings.port)
        self._clock = clock or PerfCounterClock()
        self._sleep = sleep
        self._serial: PySerialPort | None = None
        self._lock = threading.Lock()
        self._cancelled = threading.Event()
        self._last_write_ns: int | None = None

    def open(self) -> None:
        self._validate()
        self._cancelled.clear()
        module = cast(PySerialModule, self._load_serial())
        port = module.serial_for_url(self._settings.port, do_not_open=True)
        with self._lock:
            self._serial = port
        try:
            self._configure(port)
            port.open()
            if self._capabilities.buffers.supported:
                port.set_buffer_size(self._settings.rx_buffer_size, self._settings.tx_buffer_size)
            if self._settings.flush_on_open:
                port.reset_input_buffer()
                port.reset_output_buffer()
        except Exception:
            try:
                port.close()
            finally:
                with self._lock:
                    self._serial = None
            raise

    def _configure(self, port: PySerialPort) -> None:
        settings = self._settings
        module = cast(PySerialModule, self._load_serial())
        parity = {
            "none": module.PARITY_NONE,
            "even": module.PARITY_EVEN,
            "odd": module.PARITY_ODD,
            "mark": module.PARITY_MARK,
            "space": module.PARITY_SPACE,
        }
        stop_bits = {
            "1": module.STOPBITS_ONE,
            "1.5": module.STOPBITS_ONE_POINT_FIVE,
            "2": module.STOPBITS_TWO,
        }
        port.baudrate = settings.baudrate
        port.bytesize = settings.data_bits
        port.parity = parity[settings.parity]
        port.stopbits = stop_bits[settings.stop_bits]
        port.timeout = settings.read_timeout_ms / 1000
        port.write_timeout = None if self._is_rfc2217 else settings.write_timeout_ms / 1000
        port.xonxoff = settings.flow_control == "xon_xoff"
        port.rtscts = settings.flow_control == "rts_cts"
        port.dsrdtr = settings.flow_control == "dsr_dtr"
        port.inter_byte_timeout = (
            None
            if settings.inter_byte_timeout_ms is None
            else settings.inter_byte_timeout_ms / 1000
        )
        if "://" not in settings.port:
            port.exclusive = settings.exclusive
        port.dtr = settings.initial_dtr
        port.rts = settings.initial_rts
        if settings.rs485_enabled and not self._capabilities.software_rs485:
            windows = self._platform == "win32"
            port.rs485_mode = RS485Mode(
                rts_level_for_tx=settings.rs485_rts_level_for_tx,
                rts_level_for_rx=settings.rs485_rts_level_for_rx,
                loopback=settings.rs485_loopback,
                delay_before_tx=(None if windows else settings.rs485_delay_before_tx_ms / 1000),
                delay_before_rx=(None if windows else settings.rs485_delay_after_tx_ms / 1000),
            )

    def _validate(self) -> None:
        reason = serial_capability_reason(self._settings, self._platform)
        if reason:
            raise CapabilityError(reason)

    def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
        port = self._port()
        port.timeout = timeout_s
        data = port.read(max_bytes)
        return Chunk(data) if data else None

    def write(self, data: bytes, timeout_s: float) -> int:
        deadline_ns = self._write_deadline_ns(timeout_s)
        port = self._port()
        self._wait_for_turnaround()
        if self._capabilities.software_rs485 and self._settings.rs485_enabled:
            written = self._write_software_rs485(port, data, timeout_s, deadline_ns)
        else:
            written = self._write_with_byte_delay(port, data, timeout_s, deadline_ns)
        self._raise_if_write_expired(deadline_ns)
        self._last_write_ns = self._clock.monotonic_ns()
        return written

    def _write_deadline_ns(self, timeout_s: float) -> int | None:
        if math.isinf(timeout_s):
            return None
        return self._clock.monotonic_ns() + max(0, round(timeout_s * 1_000_000_000))

    def _raise_if_write_expired(self, deadline_ns: int | None) -> None:
        if deadline_ns is not None and self._clock.monotonic_ns() >= deadline_ns:
            raise TimeoutError("serial write deadline expired")

    def _write_software_rs485(
        self, port: PySerialPort, data: bytes, timeout_s: float, deadline_ns: int | None
    ) -> int:
        settings = self._settings
        port.rts = settings.rs485_rts_level_for_tx
        self._delay(settings.rs485_delay_before_tx_ms)
        try:
            written = self._write_with_byte_delay(port, data, timeout_s, deadline_ns)
            port.flush()
            self._delay(settings.rs485_delay_after_tx_ms)
            return written
        finally:
            port.rts = settings.rs485_rts_level_for_rx

    def _write_with_byte_delay(
        self, port: PySerialPort, data: bytes, timeout_s: float, deadline_ns: int | None
    ) -> int:
        if not self._settings.byte_delay_ms:
            remaining = data
            total = 0
            while remaining:
                self._raise_if_write_expired(deadline_ns)
                self._set_write_timeout(port, timeout_s, deadline_ns)
                written = port.write(remaining)
                self._raise_if_write_expired(deadline_ns)
                if written <= 0 or written > len(remaining):
                    raise OSError("pyserial made no write progress")
                total += written
                remaining = remaining[written:]
            return total
        total = 0
        for value in data:
            chunk = bytes([value])
            while chunk:
                self._raise_if_write_expired(deadline_ns)
                self._set_write_timeout(port, timeout_s, deadline_ns)
                written = port.write(chunk)
                self._raise_if_write_expired(deadline_ns)
                if written <= 0 or written > len(chunk):
                    raise OSError("pyserial made no write progress")
                total += written
                chunk = chunk[written:]
            if self._settings.byte_delay_ms and total < len(data):
                self._delay(self._settings.byte_delay_ms)
        return total

    def _set_write_timeout(
        self, port: PySerialPort, timeout_s: float, deadline_ns: int | None
    ) -> None:
        value: float | None
        if deadline_ns is not None:
            value = max(0.0, (deadline_ns - self._clock.monotonic_ns()) / 1_000_000_000)
        elif math.isinf(timeout_s):
            value = None if self._is_rfc2217 else self._settings.write_timeout_ms / 1000
        else:
            value = timeout_s
        if self._is_rfc2217:
            raw_socket = getattr(port, "_socket", None)
            if raw_socket is not None:
                raw_socket.settimeout(value)
        else:
            port.write_timeout = value

    def _wait_for_turnaround(self) -> None:
        if self._last_write_ns is None or not self._settings.min_frame_gap_ms:
            return
        target = self._last_write_ns + self._settings.min_frame_gap_ms * 1_000_000
        remaining_ns = target - self._clock.monotonic_ns()
        if remaining_ns > 0:
            self._sleep_seconds(remaining_ns / 1_000_000_000)

    def _delay(self, milliseconds: int) -> None:
        if milliseconds:
            self._sleep_seconds(milliseconds / 1000)

    def _sleep_seconds(self, seconds: float) -> None:
        if self._sleep is not None:
            self._sleep(seconds)
        elif self._cancelled.wait(seconds):
            raise OSError("serial write cancelled")

    def control(self, op: ControlOp) -> None:
        port = self._port()
        if op.kind is ControlKind.DTR:
            port.dtr = op.value
        elif op.kind is ControlKind.RTS:
            port.rts = op.value
        elif op.kind is ControlKind.BREAK:
            port.send_break(op.duration_ms / 1000)

    def line_states(self) -> LineStates:
        port = self._port()
        return LineStates(
            cts=self._line(port, "cts"),
            dsr=self._line(port, "dsr"),
            ri=self._line(port, "ri"),
            cd=self._line(port, "cd"),
        )

    @staticmethod
    def _line(port: PySerialPort, name: str) -> bool | None:
        try:
            value: Any = getattr(port, name)
        except (AttributeError, OSError):
            return None
        return bool(value) if value is not None else None

    def cancel(self) -> None:
        self._cancelled.set()
        with self._lock:
            port = self._serial
        if port is None:
            return
        endpoint = self._settings.port.lower()
        if endpoint.startswith(("socket://", "rfc2217://")):
            self._cancel_socket(port)
            return
        try:
            port.cancel_read()
        except queue.Full:
            # pyserial's loop endpoint wakes readers by inserting a sentinel.
            # A full queue already has data for the reader.
            if not endpoint.startswith("loop://"):
                raise
        port.cancel_write()

    @staticmethod
    def _cancel_socket(port: PySerialPort) -> None:
        # pyserial 3.5 socket and RFC 2217 ports lack both cancellation hooks.
        raw_socket = getattr(port, "_socket", None)
        try:
            for name in ("cancel_read", "cancel_write"):
                hook = getattr(port, name, None)
                if hook is not None:
                    hook()
        finally:
            if raw_socket is not None and hasattr(raw_socket, "shutdown"):
                try:
                    raw_socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def close(self) -> None:
        with self._lock:
            port, self._serial = self._serial, None
        if port is not None:
            port.close()

    @property
    def _is_rfc2217(self) -> bool:
        return self._settings.port.lower().startswith("rfc2217://")

    def _port(self) -> PySerialPort:
        with self._lock:
            if self._serial is None:
                raise RuntimeError("serial port is not open")
            return self._serial
