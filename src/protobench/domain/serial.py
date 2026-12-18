"""All Serial channel settings from product section 3.1, with no UI or backend dependency."""

from __future__ import annotations

import re
from dataclasses import dataclass

PARITIES = ("none", "even", "odd", "mark", "space")
STOP_BITS = ("1", "1.5", "2")
FLOW_CONTROLS = ("none", "rts_cts", "dsr_dtr", "xon_xoff")
MAX_BAUDRATE = 2**32 - 1
MAX_TIMEOUT_MS = 600_000
MAX_BUFFER_SIZE = 16 * 1024 * 1024
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True, slots=True)
class SerialSettings:
    port: str = ""
    baudrate: int = 115200
    data_bits: int = 8
    parity: str = "none"
    stop_bits: str = "1"
    flow_control: str = "none"
    initial_dtr: bool = True
    initial_rts: bool = True
    read_timeout_ms: int = 100
    write_timeout_ms: int = 1000
    inter_byte_timeout_ms: int | None = None
    rx_buffer_size: int = 4096
    tx_buffer_size: int = 4096
    flush_on_open: bool = True
    rs485_enabled: bool = False
    rs485_rts_level_for_tx: bool = True
    rs485_rts_level_for_rx: bool = False
    rs485_delay_before_tx_ms: int = 0
    rs485_delay_after_tx_ms: int = 0
    rs485_loopback: bool = False
    exclusive: bool = True
    min_frame_gap_ms: int = 0
    byte_delay_ms: int = 0
    xon_byte: int = 0x11
    xoff_byte: int = 0x13
    break_duration_ms: int = 250

    def __post_init__(self) -> None:
        if len(self.port) > 512 or _CONTROL.search(self.port):
            raise ValueError("invalid serial port")
        if isinstance(self.baudrate, bool) or not 1 <= self.baudrate <= MAX_BAUDRATE:
            raise ValueError("invalid baud rate")
        if self.data_bits not in (5, 6, 7, 8):
            raise ValueError("invalid data bits")
        if self.parity not in PARITIES or self.stop_bits not in STOP_BITS:
            raise ValueError("invalid frame format")
        if self.flow_control not in FLOW_CONTROLS:
            raise ValueError("invalid flow control")
        for flag in (self.initial_dtr, self.initial_rts, self.flush_on_open, self.exclusive):
            if not isinstance(flag, bool):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise ValueError("line flags must be bool")
        for flag in (
            self.rs485_enabled,
            self.rs485_rts_level_for_tx,
            self.rs485_rts_level_for_rx,
            self.rs485_loopback,
        ):
            if not isinstance(flag, bool):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise ValueError("RS-485 flags must be bool")
        self._range(self.read_timeout_ms, 0, MAX_TIMEOUT_MS, "read timeout")
        self._range(self.write_timeout_ms, 1, MAX_TIMEOUT_MS, "write timeout")
        if self.inter_byte_timeout_ms is not None:
            self._range(self.inter_byte_timeout_ms, 0, MAX_TIMEOUT_MS, "inter-byte timeout")
        self._range(self.rx_buffer_size, 1, MAX_BUFFER_SIZE, "RX buffer")
        self._range(self.tx_buffer_size, 1, MAX_BUFFER_SIZE, "TX buffer")
        for value in (
            self.rs485_delay_before_tx_ms,
            self.rs485_delay_after_tx_ms,
            self.min_frame_gap_ms,
            self.byte_delay_ms,
        ):
            self._range(value, 0, MAX_TIMEOUT_MS, "delay")
        self._range(self.xon_byte, 0, 255, "XON")
        self._range(self.xoff_byte, 0, 255, "XOFF")
        self._range(self.break_duration_ms, 1, MAX_TIMEOUT_MS, "break duration")

    @staticmethod
    def _range(value: int, minimum: int, maximum: int, name: str) -> None:
        if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError(f"invalid {name}")
